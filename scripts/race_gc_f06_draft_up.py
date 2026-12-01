"""并发双请求脚本 race_gc_f06_draft_up：两路抢「考核升正互斥」。

在独立临时库上起真实 HTTP 服务，两线程同刻 POST /api/imbalance/promote，
断言一路 200、一路 409，正式考核行不翻倍，第二路只落争用痕。
另加 P6 压迫段：>110 路并发同时抢升正互斥，只许一路升正、零 5xx。

用法：
    python scripts/race_gc_f06_draft_up.py
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(db_path: Path, port: int) -> subprocess.Popen:
    env = {**os.environ, "GRIDCLEAR_DB": str(db_path), "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app:app",
            "--app-dir",
            str(BACKEND),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(base + "/api/health", timeout=0.5).read()
            return proc
        except Exception:
            if proc.poll() is not None:
                raise SystemExit(f"服务启动失败，退出码 {proc.returncode}")
            time.sleep(0.1)
    proc.terminate()
    raise SystemExit("服务启动超时")


def call(method: str, url: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        return exc.code, json.loads(payload) if payload else {}


def main() -> int:
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "race_gc_f06.db"
        proc = start_server(db_path, port)
        base = f"http://127.0.0.1:{port}"
        try:
            _, login = call(
                "POST", base + "/api/login", body={"username": "dispatcher", "password": "grid123"}
            )
            token = login["token"]
            _, periods = call("GET", base + "/api/market/periods", token)
            pid = periods["items"][0]["id"]

            for i in range(2):
                code, _ = call(
                    "POST",
                    base + "/api/imbalance/draft",
                    token,
                    {"period_id": pid, "assessed_mwh": 3.0 + i, "penalty_yuan": 500.0 * (i + 1)},
                )
                assert code == 200, code
            code, _ = call("POST", base + f"/api/congestion/{pid}/lock", token, {"remark": "越限"})
            assert code == 200, code

            barrier = threading.Barrier(2)

            def hit(_i: int):
                barrier.wait(timeout=15)
                return call("POST", base + "/api/imbalance/promote", token, {"period_id": pid})

            with ThreadPoolExecutor(max_workers=2) as ex:
                outcomes = list(ex.map(hit, range(2)))

            print("双路响应:", [(code, body.get("promoted", body.get("detail"))) for code, body in outcomes])
            codes = sorted(code for code, _ in outcomes)
            failures: list[str] = []
            if codes != [200, 409]:
                failures.append(f"期望 [200, 409]，实得 {codes}")

            _, listing = call("GET", base + "/api/imbalance/list", token)
            rows = [r for r in listing["items"] if r["period_id"] == pid]
            formal = [r for r in rows if r["assessment_kind"] == "formal"]
            if len(formal) != 2:
                failures.append(f"正式考核行应为 2，实得 {len(formal)}（双成则翻倍）")
            if listing["summary"]["formal"] != 2:
                failures.append(f"summary.formal 应为 2，实得 {listing['summary']['formal']}")
            drafts_left = [r for r in rows if r["assessment_kind"] == "draft"]
            if drafts_left:
                failures.append(f"升正后不应残留草案，实得 {len(drafts_left)}")

            _, logs = call("GET", base + "/api/audit/logs?limit=300", token)
            actions = [log["action"] for log in logs["items"]]
            if actions.count("考核升正") != 1:
                failures.append(f"「考核升正」应恰 1 条，实得 {actions.count('考核升正')}")
            if "考核升正争用" not in actions:
                failures.append("缺少「考核升正争用」留痕")

            if failures:
                print("RACE FAIL")
                for f in failures:
                    print("  -", f)
                return 1
            print("RACE PASS：一路升正、一路争用，正式考核行未翻倍")

            # ===== P6 压迫段：>110 路并发抢同一升正互斥 =====
            pid2 = periods["items"][1]["id"]
            for i in range(120):
                code, _ = call(
                    "POST",
                    base + "/api/imbalance/draft",
                    token,
                    {"period_id": pid2, "assessed_mwh": 1.0, "penalty_yuan": 10.0 + i},
                )
                assert code == 200, code
            code, _ = call("POST", base + f"/api/congestion/{pid2}/lock", token, {"remark": "压迫段"})
            assert code == 200, code

            scale = 120
            pressure_barrier = threading.Barrier(scale)

            def press(_i: int):
                pressure_barrier.wait(timeout=60)
                return call("POST", base + "/api/imbalance/promote", token, {"period_id": pid2})

            started = time.time()
            with ThreadPoolExecutor(max_workers=scale) as ex:
                press_outcomes = list(ex.map(press, range(scale)))
            elapsed = time.time() - started

            press_codes = [code for code, _ in press_outcomes]
            _, listing2 = call("GET", base + "/api/imbalance/list", token)
            rows2 = [r for r in listing2["items"] if r["period_id"] == pid2]
            formal2 = [r for r in rows2 if r["assessment_kind"] == "formal"]

            print(
                f"P6 压迫：{scale} 路 / {elapsed:.2f}s / 分布 "
                f"200×{press_codes.count(200)} 409×{press_codes.count(409)} 其它×{len(press_codes) - press_codes.count(200) - press_codes.count(409)}"
            )
            press_failures = []
            if press_codes.count(200) != 1:
                press_failures.append(f"P6 压迫期望恰 1 路升正，实得 {press_codes.count(200)}")
            if any(code >= 500 for code in press_codes):
                press_failures.append("P6 压迫出现 5xx")
            if len(formal2) != 120:
                press_failures.append(f"P6 正式考核行应为 120，实得 {len(formal2)}")
            # summary 是全局口径：第一段 2 行 + 压迫段 120 行
            if listing2["summary"]["formal"] != 122:
                press_failures.append(f"P6 summary.formal 应为 122，实得 {listing2['summary']['formal']}")

            if press_failures:
                print("P6 FAIL")
                for f in press_failures:
                    print("  -", f)
                return 1
            print("P6 PASS")
            return 0
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())

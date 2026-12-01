"""gridclear-06 争用段：两路抢「考核升正互斥」不得双成。

失败口径：两路并发升正同一时段影子草案，未加互斥时两路都成功、formal
考核行翻倍。修复口径：赢家原子升正；第二路只留「考核升正争用」痕，
正式考核栏禁落。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import app
from db import init_db


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "gc06_race.db")
    init_db()
    yield


def _auth(c: TestClient) -> dict:
    token = c.post(
        "/api/login", json={"username": "dispatcher", "password": "grid123"}
    ).json()["token"]
    return {"Authorization": "Bearer " + token}


def _period(c: TestClient, h: dict) -> int:
    return c.get("/api/market/periods", headers=h).json()["items"][0]["id"]


def _rows(c: TestClient, h: dict, pid: int) -> list[dict]:
    items = c.get("/api/imbalance/list", headers=h).json()["items"]
    return [r for r in items if r["period_id"] == pid]


def test_concurrent_promote_has_single_winner_and_loser_only_leaves_trace():
    c = TestClient(app)
    h = _auth(c)
    pid = _period(c, h)
    draft_ids = []
    for i in range(2):
        draft_ids.append(
            c.post(
                "/api/imbalance/draft",
                headers=h,
                json={
                    "period_id": pid,
                    "assessed_mwh": 3.0 + i,
                    "penalty_yuan": 500.0 * (i + 1),
                },
            ).json()["id"]
        )
    c.post(f"/api/congestion/{pid}/lock", headers=h, json={"remark": "越限"})

    barrier = threading.Barrier(2)

    def call(_):
        barrier.wait(timeout=10)
        r = c.post("/api/imbalance/promote", headers=h, json={"period_id": pid})
        return r.status_code, r.json()

    with ThreadPoolExecutor(max_workers=2) as ex:
        outcomes = list(ex.map(call, range(2)))

    codes = sorted(code for code, _ in outcomes)
    assert codes == [200, 409], outcomes

    winner = next(body for code, body in outcomes if code == 200)
    loser = next(body for code, body in outcomes if code == 409)
    assert winner["promoted"] == 2
    assert "争用" in loser["detail"] or "升正" in loser["detail"]

    rows = _rows(c, h, pid)
    formal = [r for r in rows if r["assessment_kind"] == "formal"]
    assert len(formal) == 2, "两路双成会把正式考核行写重"
    assert {r["id"] for r in formal} == set(draft_ids)
    assert all(r["promotion_state"] == "promoted" for r in formal)

    logs = c.get("/api/audit/logs", headers=h).json()["items"]
    assert sum(1 for log in logs if log["action"] == "考核升正") == 1
    assert any(
        log["action"] == "考核升正争用" and log["target"] == f"period:{pid}"
        for log in logs
    ), "第二路须留考核升正争用痕"

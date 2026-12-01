"""gridclear-06 甲写法：未锁阻塞段的影子考核草案不得升正。

复现夹具「阻塞未锁却升正考核草案」：先建影子草案，阻塞段保持未锁，
再请求升正。正确口径（甲）：阻塞锁核验与升正绑同一事务；未锁则事务
失败，imbalance_assessments 中 formal 行不得增加。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import app
from db import init_db


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "gc06_promote.db")
    init_db()
    yield


def _auth(c: TestClient, user: str = "dispatcher", password: str = "grid123") -> dict:
    token = c.post(
        "/api/login", json={"username": user, "password": password}
    ).json()["token"]
    return {"Authorization": "Bearer " + token}


def _first_period(c: TestClient, h: dict) -> int:
    return c.get("/api/market/periods", headers=h).json()["items"][0]["id"]


def _save_draft(c: TestClient, h: dict, pid: int, mwh: float = 7.5, fee: float = 900.0) -> int:
    r = c.post(
        "/api/imbalance/draft",
        headers=h,
        json={"period_id": pid, "assessed_mwh": mwh, "penalty_yuan": fee},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _rows(c: TestClient, h: dict, pid: int) -> list[dict]:
    items = c.get("/api/imbalance/list", headers=h).json()["items"]
    return [r for r in items if r["period_id"] == pid]


def _formal(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["assessment_kind"] == "formal"]


def test_unlocked_shadow_draft_promote_rejected_and_formal_rows_unchanged():
    c = TestClient(app)
    h = _auth(c)
    pid = _first_period(c, h)
    draft_id = _save_draft(c, h, pid)

    # 夹具：阻塞段未锁
    lock_rows = c.get("/api/congestion/status", headers=h).json()["items"]
    assert not [r for r in lock_rows if r["period_id"] == pid and r["locked"]]

    before = _formal(_rows(c, h, pid))
    resp = c.post("/api/imbalance/promote", headers=h, json={"period_id": pid})
    assert resp.status_code == 409, resp.text
    assert "未锁" in resp.json()["detail"]

    after_rows = _rows(c, h, pid)
    after = _formal(after_rows)
    assert len(after) == len(before) == 0

    draft = next(r for r in after_rows if r["id"] == draft_id)
    assert draft["assessment_kind"] == "draft"
    assert draft["is_formal"] is False
    assert draft["promotion_state"] == "shadow"

    logs = c.get("/api/audit/logs", headers=h).json()["items"]
    assert any(
        log["action"] == "考核升正驳回" and log["target"] == f"period:{pid}"
        for log in logs
    ), "未锁升正被拒后须留下驳回留痕"


def test_locked_shadow_draft_promotes_with_formal_rows_in_same_window():
    c = TestClient(app)
    h = _auth(c)
    pid = _first_period(c, h)
    draft_id = _save_draft(c, h, pid, mwh=11.25, fee=2400.0)
    assert (
        c.post(
            f"/api/congestion/{pid}/lock", headers=h, json={"remark": "断面越限"}
        ).status_code
        == 200
    )

    resp = c.post("/api/imbalance/promote", headers=h, json={"period_id": pid})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["congestion_locked"] is True
    assert body["promoted"] == 1
    # 草案与锁态正式行同事务：前后计数须闭合
    assert body["formal_rows_after"] == body["formal_rows_before"] + body["promoted"]

    rows = _rows(c, h, pid)
    promoted = next(r for r in rows if r["id"] == draft_id)
    assert promoted["assessment_kind"] == "formal"
    assert promoted["is_formal"] is True
    assert promoted["promotion_state"] == "promoted"
    assert len(_formal(rows)) == body["formal_rows_after"]

    logs = c.get("/api/audit/logs", headers=h).json()["items"]
    assert any(
        log["action"] == "考核升正" and log["target"] == f"period:{pid}"
        for log in logs
    )

    # 升正互斥只覆盖当次窗口：后续新草案仍可再次升正
    later_id = _save_draft(c, h, pid, mwh=2.0, fee=50.0)
    again = c.post("/api/imbalance/promote", headers=h, json={"period_id": pid})
    assert again.status_code == 200, again.text
    assert again.json()["promoted"] == 1
    assert next(r for r in _rows(c, h, pid) if r["id"] == later_id)[
        "assessment_kind"
    ] == "formal"


def test_unlocked_rejection_does_not_leak_partial_formal_rows():
    c = TestClient(app)
    h = _auth(c)
    pid = _first_period(c, h)
    for i in range(3):
        _save_draft(c, h, pid, mwh=1.0 + i, fee=100.0 * (i + 1))

    before = len(_formal(_rows(c, h, pid)))
    for _ in range(2):
        resp = c.post("/api/imbalance/promote", headers=h, json={"period_id": pid})
        assert resp.status_code == 409, resp.text
    after = len(_formal(_rows(c, h, pid)))
    assert after == before == 0
    assert len([r for r in _rows(c, h, pid) if r["assessment_kind"] == "draft"]) == 3


def test_promote_unknown_period_is_404():
    c = TestClient(app)
    h = _auth(c)
    resp = c.post("/api/imbalance/promote", headers=h, json={"period_id": 999999})
    assert resp.status_code == 404, resp.text

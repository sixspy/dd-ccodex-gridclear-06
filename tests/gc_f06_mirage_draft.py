"""gridclear-06 影子草案假绿：偏差考核页不得把未升正草案映成已升正。

正式考核区（绿）只认 assessment_kind == 'formal'。草案在阻塞未锁时是
影子草案，锁定但未升正时是待升正；两种都不得出现「已升正」或 formal
绿态。该口径由偏差考核服务投影到 list 接口，并由偏差考核页消费。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import app
from db import init_db

VIEW = Path(__file__).resolve().parents[1] / "frontend" / "js" / "views" / "imbalance_view.js"


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "gc06_mirage.db")
    init_db()
    yield


def _auth(c: TestClient) -> dict:
    token = c.post(
        "/api/login", json={"username": "dispatcher", "password": "grid123"}
    ).json()["token"]
    return {"Authorization": "Bearer " + token}


def _period(c: TestClient, h: dict) -> int:
    return c.get("/api/market/periods", headers=h).json()["items"][0]["id"]


def _draft(c: TestClient, h: dict, pid: int) -> int:
    return c.post(
        "/api/imbalance/draft",
        headers=h,
        json={"period_id": pid, "assessed_mwh": 4.5, "penalty_yuan": 600.0},
    ).json()["id"]


def _list(c: TestClient, h: dict) -> dict:
    return c.get("/api/imbalance/list", headers=h).json()


def _row(body: dict, row_id: int) -> dict:
    return next(r for r in body["items"] if r["id"] == row_id)


def test_unlocked_shadow_draft_is_not_mapped_to_promoted():
    c = TestClient(app)
    h = _auth(c)
    pid = _period(c, h)
    rid = _draft(c, h, pid)

    body = _list(c, h)
    row = _row(body, rid)
    assert row["assessment_kind"] == "draft"
    assert row["is_formal"] is False
    assert row["promotion_state"] == "shadow"
    assert row["promotion_state"] != "promoted"
    assert row["promotion_label"] != "已升正"
    assert "影子" in row["promotion_label"]
    # 正式考核区计数只认 formal，草案不得点绿
    assert body["summary"]["formal"] == 0
    assert body["summary"]["shadow"] >= 1


def test_locked_but_unpromoted_draft_is_pending_not_green():
    c = TestClient(app)
    h = _auth(c)
    pid = _period(c, h)
    rid = _draft(c, h, pid)
    c.post(f"/api/congestion/{pid}/lock", headers=h, json={"remark": "越限"})

    body = _list(c, h)
    row = _row(body, rid)
    assert row["assessment_kind"] == "draft"
    assert row["is_formal"] is False
    assert row["promotion_state"] == "pending_promotion"
    assert row["promotion_label"] == "待升正"
    assert body["summary"]["formal"] == 0


def test_mirage_clears_only_after_real_promotion():
    c = TestClient(app)
    h = _auth(c)
    pid = _period(c, h)
    rid = _draft(c, h, pid)
    c.post(f"/api/congestion/{pid}/lock", headers=h, json={"remark": "越限"})
    assert _row(_list(c, h), rid)["promotion_state"] == "pending_promotion"

    resp = c.post("/api/imbalance/promote", headers=h, json={"period_id": pid})
    assert resp.status_code == 200, resp.text

    body = _list(c, h)
    row = _row(body, rid)
    assert row["is_formal"] is True
    assert row["promotion_state"] == "promoted"
    assert row["promotion_label"] == "已升正"
    assert body["summary"]["formal"] == 1
    assert body["summary"]["shadow"] == 0


def test_imbalance_page_green_state_is_gated_by_is_formal():
    source = VIEW.read_text(encoding="utf-8")
    # 绿态只能由服务端 is_formal 决定；草案走 draft 色。
    assert 'a.is_formal ? \'formal\' : \'draft\'' in source
    assert "a.is_formal ? 'pill formal' : 'pill draft'" in source
    assert "promotion_label" in source
    # 页面不得把草案写死成「已升正」
    assert "已升正" not in source or "promotion_label" in source

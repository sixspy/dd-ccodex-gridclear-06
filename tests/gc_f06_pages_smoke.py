"""gridclear-06 五页点开：出清看板 / 结算流水 / 阻塞锁 / 偏差考核 / 操作审计。

无浏览器环境下的等效点开：① 每个页面模板引用的绑定必须由 app.js 的
setup 返回；② 五页各自的后备接口须返回 200 且载荷齐备。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import app
from db import init_db

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ROOT / "frontend" / "js" / "views"
APP_JS = ROOT / "frontend" / "js" / "app.js"

PAGES = {
    "出清看板": "clearing_board.js",
    "结算流水": "settlement_ledger.js",
    "阻塞锁": "congestion_view.js",
    "偏差考核": "imbalance_view.js",
    "操作审计": "audit_view.js",
}

# 模板里出现但不是 setup 绑定的名字（Vue 内建 / 关键字 / 字面量）
BUILTINS = {
    "Vue",
    "true",
    "false",
    "null",
    "undefined",
    "Math",
    "Object",
    "Number",
    "String",
    "JSON",
    "in",
    "of",
    "typeof",
    "item",
}

BINDING_RE = re.compile(r"""(?::[\w-]+|@[\w.]+|v-model(?:\.[\w]+)?|v-if|v-for|v-show)\s*=\s*["']([^"']+)["']""")
STRING_RE = re.compile(r"""'[^']*'|"[^"]*"|`[^`]*`""")
MEMBER_RE = re.compile(r"\.\s*[A-Za-z_$][\w$]*")
IDENT_RE = re.compile(r"(?<![\w$.])[A-Za-z_$][\w$]*")


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "gc06_pages.db")
    init_db()
    yield


def _setup_return_names() -> set[str]:
    source = APP_JS.read_text(encoding="utf-8")
    block = re.search(r"return \{(.*?)\n    \};", source, re.S)
    assert block, "app.js setup 未找到 return 块"
    return set(re.findall(r"^\s*([A-Za-z_$][\w$]*),?\s*$", block.group(1), re.M))


def _root_identifiers(expr: str) -> set[str]:
    stripped = STRING_RE.sub("", expr)
    stripped = MEMBER_RE.sub("", stripped)  # 去掉 a.period_code 这类成员访问
    return set(IDENT_RE.findall(stripped))


def _template_identifiers(template: str) -> set[str]:
    names: set[str] = set()
    for expr in BINDING_RE.findall(template):
        names |= _root_identifiers(expr)
    for expr in re.findall(r"\{\{(.*?)\}\}", template, re.S):
        names |= _root_identifiers(expr)
    return names


def _loop_aliases(template: str) -> set[str]:
    aliases: set[str] = set()
    for expr in re.findall(r"""v-for\s*=\s*["']\(?([^"']+)["']""", template):
        left = expr.split(" in ")[0].split(" of ")[0]
        aliases |= set(IDENT_RE.findall(left))
    return aliases


@pytest.mark.parametrize("page,filename", PAGES.items(), ids=list(PAGES))
def test_page_bindings_are_exposed_by_setup(page: str, filename: str):
    source = (VIEWS / filename).read_text(encoding="utf-8")
    exposed = _setup_return_names()
    # v-for 局部别名（a / row / k / p）不是 setup 绑定
    local = _loop_aliases(source)
    missing = _template_identifiers(source) - exposed - BUILTINS - local
    assert not missing, f"{page} 页面引用了未暴露的绑定: {sorted(missing)}"


def test_five_pages_backing_endpoints():
    c = TestClient(app)
    token = c.post(
        "/api/login", json={"username": "dispatcher", "password": "grid123"}
    ).json()["token"]
    h = {"Authorization": "Bearer " + token}
    pid = c.get("/api/market/periods", headers=h).json()["items"][0]["id"]

    # 造一条待看数据：影子草案 + 锁定
    c.post(
        "/api/imbalance/draft",
        headers=h,
        json={"period_id": pid, "assessed_mwh": 2.5, "penalty_yuan": 300.0},
    )
    c.post(f"/api/congestion/{pid}/lock", headers=h, json={"remark": "五页点检"})

    board = c.get(f"/api/market/dashboard/{pid}", headers=h)
    assert board.status_code == 200
    assert {"gate_state", "congestion_locked", "formal_settlement_mwh"} <= set(board.json())

    ledger = c.get("/api/settlements/ledger", headers=h)
    assert ledger.status_code == 200 and "items" in ledger.json()

    congestion = c.get("/api/congestion/status", headers=h)
    assert congestion.status_code == 200
    assert any(r["period_id"] == pid and r["locked"] for r in congestion.json()["items"])

    imbalance = c.get("/api/imbalance/list", headers=h)
    assert imbalance.status_code == 200
    body = imbalance.json()
    assert {"items", "summary"} <= set(body)
    row = next(r for r in body["items"] if r["period_id"] == pid)
    assert row["promotion_state"] == "pending_promotion"
    assert row["promotion_label"] == "待升正"
    assert row["is_formal"] is False

    audit = c.get("/api/audit/logs", headers=h)
    assert audit.status_code == 200 and "items" in audit.json()

    summary = c.get("/api/audit/clearing_summary", headers=h)
    assert summary.status_code == 200


def test_index_and_static_views_served():
    c = TestClient(app)
    idx = c.get("/")
    assert idx.status_code == 200 and "电力现货出清台" in idx.text
    for filename in PAGES.values():
        asset = c.get(f"/static/js/views/{filename}")
        assert asset.status_code == 200, filename

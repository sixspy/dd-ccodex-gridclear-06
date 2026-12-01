"""偏差考核：正式入账须先有阻塞锁；影子草案锁定后方可升正。

升正口径（甲）：阻塞锁核验与草案→正式行改写绑在同一 SQLite 事务内，
未锁则整笔失败、正式考核行零增。两路并发升正争用「考核升正互斥」，
仅一路原子并入正式考核栏，另一路只留争用痕。
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher
from db import congestion_is_locked, connect, now_iso, write_audit

router = APIRouter(tags=["imbalance"])

PROMOTION_MUTEX_PREFIX = "考核升正互斥"
PROMOTION_LABELS = {
    "shadow": "影子草案",
    "pending_promotion": "待升正",
    "promoted": "已升正",
}


class AssessFormalIn(BaseModel):
    period_id: int
    assessed_mwh: float
    penalty_yuan: float


class AssessDraftIn(BaseModel):
    period_id: int
    assessed_mwh: float
    penalty_yuan: float


class PromoteIn(BaseModel):
    period_id: int


def promotion_mutex_key(period_id: int) -> str:
    return f"{PROMOTION_MUTEX_PREFIX}:{period_id}"


def _mutex_is_live(conn: sqlite3.Connection, mutex: str) -> sqlite3.Row | None:
    """互斥行在 TTL 内才算占用；过期行视为可抢，避免一次崩溃永久锁死升正口。"""
    row = conn.execute(
        "SELECT holder, acquired_at, ttl_seconds FROM row_locks WHERE lock_key=?",
        (mutex,),
    ).fetchone()
    if not row:
        return None
    try:
        from datetime import datetime

        held = datetime.fromisoformat(row["acquired_at"])
        age = (datetime.now() - held).total_seconds()
    except (TypeError, ValueError):
        age = float("inf")
    if age > row["ttl_seconds"]:
        conn.execute("DELETE FROM row_locks WHERE lock_key=?", (mutex,))
        return None
    return row


def _locked_periods(conn: sqlite3.Connection, period_ids: set[int]) -> set[int]:
    if not period_ids:
        return set()
    rows = conn.execute(
        "SELECT period_id FROM congestion_locks WHERE locked=1"
    ).fetchall()
    return {r["period_id"] for r in rows} & period_ids


def project_assessment(row: sqlite3.Row, locked: bool) -> dict:
    """把存储态投影成考核页可消费的锁态/升正态，绿态只认 is_formal。"""
    item = dict(row)
    is_formal = item["assessment_kind"] == "formal"
    if is_formal:
        state = "promoted"
    elif locked:
        state = "pending_promotion"
    else:
        state = "shadow"
    item["is_formal"] = is_formal
    item["congestion_locked"] = bool(locked)
    item["promotion_state"] = state
    item["promotion_label"] = PROMOTION_LABELS[state]
    return item


def _formal_count(conn: sqlite3.Connection, period_id: int) -> int:
    return conn.execute(
        """SELECT COUNT(*) c FROM imbalance_assessments
           WHERE period_id=? AND assessment_kind='formal'""",
        (period_id,),
    ).fetchone()["c"]


@router.get("/api/imbalance/list")
def list_assessments(authorization: AuthHeader):
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT ia.*, dp.period_code, md.trade_date
               FROM imbalance_assessments ia
               JOIN delivery_periods dp ON dp.id=ia.period_id
               JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY ia.id DESC"""
        ).fetchall()
        locked = _locked_periods(conn, {r["period_id"] for r in rows})
    items = [project_assessment(r, r["period_id"] in locked) for r in rows]
    summary = {"formal": 0, "shadow": 0, "pending_promotion": 0}
    for item in items:
        summary["formal"] += 1 if item["is_formal"] else 0
        if not item["is_formal"]:
            summary[item["promotion_state"]] += 1
    return {"items": items, "summary": summary}


@router.post("/api/imbalance/draft")
def assess_draft(body: AssessDraftIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        if not conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (body.period_id,)
        ).fetchone():
            raise HTTPException(404, "交割时段不存在")
        cur = conn.execute(
            """INSERT INTO imbalance_assessments(period_id,assessed_mwh,penalty_yuan,
               assessment_kind,created_at,created_by)
               VALUES (?,?,?,?,?,?)""",
            (
                body.period_id,
                body.assessed_mwh,
                body.penalty_yuan,
                "draft",
                now_iso(),
                user,
            ),
        )
        write_audit(conn, user, "考核草案", f"period:{body.period_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "assessment_kind": "draft"}


@router.post("/api/imbalance/assess_formal")
def assess_formal(body: AssessFormalIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        if not conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (body.period_id,)
        ).fetchone():
            raise HTTPException(404, "交割时段不存在")
        # 条件写入：锁态核验与正式行插入在同一语句同一事务窗口。
        cur = conn.execute(
            """INSERT INTO imbalance_assessments(period_id,assessed_mwh,penalty_yuan,
               assessment_kind,created_at,created_by)
               SELECT ?,?,?,?,?,? WHERE EXISTS
                 (SELECT 1 FROM congestion_locks WHERE period_id=? AND locked=1)""",
            (
                body.period_id,
                body.assessed_mwh,
                body.penalty_yuan,
                "formal",
                now_iso(),
                user,
                body.period_id,
            ),
        )
        if cur.rowcount != 1:
            write_audit(
                conn,
                user,
                "正式考核驳回",
                f"period:{body.period_id}",
                {"reason": "congestion_unlocked"},
            )
            conn.commit()
            raise HTTPException(409, "阻塞段未锁定，禁止正式偏差考核入账")
        write_audit(conn, user, "正式偏差考核", f"period:{body.period_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "assessment_kind": "formal"}


@router.post("/api/imbalance/promote")
def promote_shadow_drafts(body: PromoteIn, authorization: AuthHeader):
    """影子考核草案升正：锁核验与正式行改写同事务，互斥键防双成。"""
    user = require_dispatcher(authorization)
    mutex = promotion_mutex_key(body.period_id)
    conn = connect()
    try:
        # 立即写事务：两路争用在此排队，后到者看到已提交的锁态/互斥/草案。
        conn.execute("BEGIN IMMEDIATE")

        if not conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (body.period_id,)
        ).fetchone():
            conn.rollback()
            raise HTTPException(404, "交割时段不存在")

        if not congestion_is_locked(conn, body.period_id):
            write_audit(
                conn,
                user,
                "考核升正驳回",
                f"period:{body.period_id}",
                {"reason": "congestion_unlocked", "mutex": mutex},
            )
            conn.commit()
            raise HTTPException(409, "阻塞段未锁定，影子考核草案不得升正")

        busy = _mutex_is_live(conn, mutex)
        drafts = conn.execute(
            """SELECT id FROM imbalance_assessments
               WHERE period_id=? AND assessment_kind='draft' ORDER BY id""",
            (body.period_id,),
        ).fetchall()
        if busy or not drafts:
            write_audit(
                conn,
                user,
                "考核升正争用",
                f"period:{body.period_id}",
                {
                    "mutex": mutex,
                    "reason": "mutex_held" if busy else "no_draft",
                    "holder": busy["holder"] if busy else None,
                },
            )
            conn.commit()
            if busy:
                raise HTTPException(409, "考核升正争用：该时段升正互斥已被持有")
            raise HTTPException(409, "考核升正争用：无待升正影子草案")

        conn.execute(
            """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
               VALUES (?,?,?,?)""",
            (mutex, user, now_iso(), 300),
        )

        before = _formal_count(conn, body.period_id)
        ids = [d["id"] for d in drafts]
        placeholders = ",".join("?" * len(ids))
        conn.execute(
            f"""UPDATE imbalance_assessments
                SET assessment_kind='formal', promoted_at=?, promoted_by=?
                WHERE id IN ({placeholders}) AND assessment_kind='draft'""",
            (now_iso(), user, *ids),
        )
        after = _formal_count(conn, body.period_id)
        promoted = after - before
        if promoted != len(ids):
            # 账实不符则整笔回滚，正式考核栏零增。
            conn.rollback()
            raise HTTPException(409, "考核升正账实不符，整笔回滚")

        conn.execute(
            """INSERT INTO imbalance_promotions(period_id,promoted_at,promoted_by,
               draft_count,formal_rows_after) VALUES (?,?,?,?,?)
               ON CONFLICT(period_id) DO UPDATE SET promoted_at=excluded.promoted_at,
                 promoted_by=excluded.promoted_by, draft_count=excluded.draft_count,
                 formal_rows_after=excluded.formal_rows_after""",
            (body.period_id, now_iso(), user, promoted, after),
        )
        write_audit(
            conn,
            user,
            "考核升正",
            f"period:{body.period_id}",
            {"promoted": promoted, "formal_rows_after": after, "mutex": mutex},
        )
        conn.commit()
    finally:
        conn.close()

    # 互斥行只覆盖本次升正窗口；落账后放行，后续批草案仍可升正。
    with connect() as cleanup:
        cleanup.execute(
            "DELETE FROM row_locks WHERE lock_key=? AND holder=?", (mutex, user)
        )
        cleanup.commit()

    return {
        "period_id": body.period_id,
        "promoted": promoted,
        "congestion_locked": True,
        "formal_rows_before": before,
        "formal_rows_after": after,
        "mutex": mutex,
    }

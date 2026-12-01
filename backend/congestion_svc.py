"""阻塞管理锁定：锁定后方许正式偏差考核入账。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher
from db import connect, now_iso, write_audit, write_history

router = APIRouter(tags=["congestion"])


class LockRemarkIn(BaseModel):
    remark: str = ""


@router.get("/api/congestion/status")
def congestion_status(authorization: AuthHeader):
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT cl.period_id, cl.locked, cl.locked_by, cl.locked_at, cl.remark,
                      dp.period_code, md.trade_date
               FROM congestion_locks cl
               JOIN delivery_periods dp ON dp.id=cl.period_id
               JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY md.trade_date, dp.hour_start"""
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/congestion/{period_id}/lock")
def lock_congestion(period_id: int, body: LockRemarkIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        if not conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (period_id,)
        ).fetchone():
            raise HTTPException(404, "交割时段不存在")
        # 锁行缺失时补 0 值行，保证下面的条件更新有行可打。
        conn.execute(
            "INSERT OR IGNORE INTO congestion_locks(period_id,locked) VALUES (?,0)",
            (period_id,),
        )
        # 以 locked=0 为条件原子加锁：并发双锁只有一路计入变更。
        cur = conn.execute(
            """UPDATE congestion_locks SET locked=1, locked_by=?, locked_at=?, remark=?
               WHERE period_id=? AND locked=0""",
            (user, now_iso(), body.remark, period_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise HTTPException(409, "阻塞段已锁定")
        write_history(conn, "congestion_locks", period_id, "locked", 0, 1, user)
        write_audit(conn, user, "阻塞锁定", f"period:{period_id}", {"remark": body.remark})
        conn.commit()
    return {"period_id": period_id, "locked": True}
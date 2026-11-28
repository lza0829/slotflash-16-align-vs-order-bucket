from __future__ import annotations
from fastapi import APIRouter, Query
from app.db import connect, db
from app.services import near_projection as near

router = APIRouter(tags=["校验屏"])

# 全局唯一口径：写闪单页灯为真源，近单投影为同事务物化的派生桶
真源口径 = {
    "真源": "写闪单页状态灯",
    "投影定位": "同事务物化派生桶，分叉时向页灯收敛，禁止自说自话",
    "亮完好条件": "写闪单=已完成 且 目标槽旁读=完好 且 槽固件=单固件",
    "失败在途": "已失败单 in_flight=0，禁止挂在途",
    "可重放": "rebuild_projection 由 flash_orders+slots 确定性重算，幂等收敛",
}


@router.get("/校验")
def align_snapshot(听: str = Query(default="页", pattern="^(页|投影戳)$")):
    with db() as conn:
        slots = conn.execute(
            """
            SELECT s.board_id, b.name AS board_name, s.slot_key, s.role, s.write_state,
                   s.boot_color, b.active_slot
            FROM slots s JOIN boards b ON b.id=s.board_id
            ORDER BY s.board_id, s.slot_key
            """
        ).fetchall()
        boots = conn.execute(
            "SELECT board_id, color, fail_streak, pending_slot FROM boot_chain"
        ).fetchall()
        policy = conn.execute("SELECT mode, hold_sec FROM rollback_policy WHERE id=1").fetchone()
        near_rows = near.aligned_rows(conn, source=听)
        分叉 = [r for r in near_rows if not r["三方一致"]]
        return {
            "闪槽投影": [dict(r) for r in slots],
            "启动链投影": [dict(r) for r in boots],
            # 近单：页灯/投影戳/槽旁读三路对读，听谁只改呈现
            "写闪近单": near_rows,
            "近单口径": 真源口径,
            "近单听谁": 听,
            "近单分叉数": len(分叉),
            "近单全收敛": len(分叉) == 0,
            "回退拨": dict(policy) if policy else {},
        }


@router.post("/校验/刷近单投影")
def refresh_near_projection():
    """确定性重放近单投影桶：脏桶/落后投影/脏槽旁读一律向写闪单页灯收敛。

    独立事务（调用方无在途事务）；若在调用方事务内调用，则随该事务同成败。
    """
    with db() as conn:
        corrections = near.rebuild_projection(conn)
        return {
            "真源": 真源口径["真源"],
            "纠偏条数": len(corrections),
            "纠偏明细": corrections,
        }

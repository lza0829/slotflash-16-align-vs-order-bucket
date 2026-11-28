from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.db import db
from app.services.common import now_iso
from app.services import near_projection as near

router = APIRouter(tags=["写闪单"])


class FlashBody(BaseModel):
    board_id: int
    target_slot: str = Field(pattern="^[AB]$")
    firmware_id: int


class CloseBody(BaseModel):
    # 收口结局：成功 -> 已完成/完好；失败 -> 已失败/写败（失败单投影不得挂在途）
    outcome: str = Field(default="成功", pattern="^(成功|失败)$")


@router.get("/写闪单")
def list_orders():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT o.id, o.board_id, b.name AS board_name, o.target_slot, o.firmware_id,
                   f.version AS firmware_version, o.status, o.note, o.created_at, o.version
            FROM flash_orders o
            JOIN boards b ON b.id = o.board_id
            JOIN firmwares f ON f.id = o.firmware_id
            ORDER BY o.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/写闪单")
def create_order(body: FlashBody):
    with db() as conn:
        board = conn.execute("SELECT * FROM boards WHERE id=?", (body.board_id,)).fetchone()
        fw = conn.execute("SELECT * FROM firmwares WHERE id=?", (body.firmware_id,)).fetchone()
        slot = conn.execute(
            "SELECT * FROM slots WHERE board_id=? AND slot_key=?",
            (body.board_id, body.target_slot),
        ).fetchone()
        if not board or not fw or not slot:
            raise HTTPException(400, "板卡/固件/槽位不存在")
        ts = now_iso()
        # 同一事务：写闪单页灯、目标槽旁读、近单投影桶三者同成败
        cur = conn.execute(
            """
            INSERT INTO flash_orders(board_id, target_slot, firmware_id, status, note, created_at, version)
            VALUES (?,?,?,?,?,?,1)
            """,
            (body.board_id, body.target_slot, body.firmware_id, near.ST_WRITING, "开写闪", ts),
        )
        oid = cur.lastrowid
        conn.execute(
            "UPDATE slots SET write_state=?, firmware_id=? WHERE id=?",
            (near.ST_WRITING, body.firmware_id, slot["id"]),
        )
        order = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        near.upsert_projection(conn, order, ts)
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("写闪", f"order-{oid}", f"开写闪 {board['name']}/{body.target_slot}", ts),
        )
        return dict(order)


@router.post("/写闪单/{oid}/收口")
def close_order(oid: int, body: CloseBody | None = None):
    outcome = (body.outcome if body else "成功")
    with db() as conn:
        o = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        if not o:
            raise HTTPException(404, "写闪单不存在")
        if outcome == "成功":
            new_status, slot_state, note = near.ST_DONE, "完好", "收口成功"
        else:
            new_status, slot_state, note = near.ST_FAILED, "写败", "收口失败"
        ts = now_iso()
        # 原子 compare-and-set：仅当页灯仍是写闪中才改状态并升版。
        # 双人并发收口时，SQLite 行写锁 + 条件 WHERE 保证只有一个事务能改到，另一个 0 行，
        # 页灯版本因此只升一次，杜绝二次改写。
        cur = conn.execute(
            """
            UPDATE flash_orders SET status=?, note=?, version=version+1
            WHERE id=? AND status=?
            """,
            (new_status, note, oid, near.ST_WRITING),
        )
        if cur.rowcount == 0:
            # 已被并发收口：幂等返回当前单，不重复写槽/投影/事件
            return dict(conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone())
        conn.execute(
            "UPDATE slots SET write_state=? WHERE board_id=? AND slot_key=?",
            (slot_state, o["board_id"], o["target_slot"]),
        )
        order = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        near.upsert_projection(conn, order, ts)
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("写闪收口", f"order-{oid}", f"收口为{new_status}（{outcome}）", ts),
        )
        return dict(order)

"""近单投影服务。

口径甲（全局唯一）：写闪单页状态灯为真源，近单投影是同事务物化的派生桶。
- 写闪单（flash_orders）是规范记录，携带单调递增的页灯版本 version；
- near_order_projection 是投影桶，携带 source_version（跟随页灯版本）与自身投影戳 version；
- 一切分叉一律让投影桶、目标槽旁读向写闪单页灯收敛，投影不得自说自话；
- rebuild_projection() 是确定性重放函数：由 flash_orders + slots 重算整张投影桶，
  任意脏库重放即向真源收敛且幂等，可反复调用。

读路径可重放：aligned_rows() 在一次只读连接里同时给出页灯、投影戳、槽旁读三路原始值，
调用方选「听页」或「听投影戳」只是呈现差异，落库真相只有一个。
"""
from __future__ import annotations

from app.services.common import now_iso

# 写闪单页灯三态
ST_WRITING = "写闪中"
ST_DONE = "已完成"
ST_FAILED = "已失败"

# 页灯 -> 目标槽应有的写态（投影桶不得另立口径）
ORDER_TO_SLOT_STATE = {
    ST_WRITING: "写闪中",
    ST_DONE: "完好",
    ST_FAILED: "写败",
}

# 页灯 -> 近单投影灯语与在途标记
def derive_lamp(order_status: str) -> str:
    if order_status == ST_WRITING:
        return "在途"
    if order_status == ST_DONE:
        return "完好"
    if order_status == ST_FAILED:
        return "失败"
    return "未知"


def expected_slot_state(order_status: str) -> str:
    return ORDER_TO_SLOT_STATE.get(order_status, "未知")


def is_in_flight(order_status: str) -> int:
    return 1 if order_status == ST_WRITING else 0


def _slot_side_read(conn, board_id: int, target_slot: str):
    return conn.execute(
        "SELECT id, write_state, firmware_id FROM slots WHERE board_id=? AND slot_key=?",
        (board_id, target_slot),
    ).fetchone()


def upsert_projection(conn, order, ts: str | None = None) -> None:
    """把一张写闪单同事务物化进投影桶。须在写闪单/槽位改写所在的同一事务里调用。"""
    ts = ts or now_iso()
    slot = _slot_side_read(conn, order["board_id"], order["target_slot"])
    slot_state = slot["write_state"] if slot else "无槽"
    conn.execute(
        """
        INSERT INTO near_order_projection(
            order_id, board_id, target_slot, firmware_id, order_status, slot_state,
            lamp, in_flight, source_version, version, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,1,?)
        ON CONFLICT(order_id) DO UPDATE SET
            order_status=excluded.order_status,
            slot_state=excluded.slot_state,
            lamp=excluded.lamp,
            in_flight=excluded.in_flight,
            source_version=excluded.source_version,
            version=near_order_projection.version + 1,
            updated_at=excluded.updated_at
        """,
        (
            order["id"],
            order["board_id"],
            order["target_slot"],
            order["firmware_id"],
            order["status"],
            slot_state,
            derive_lamp(order["status"]),
            is_in_flight(order["status"]),
            order["version"],
            ts,
        ),
    )


def _log_correction(conn, correction: dict, ts: str) -> None:
    conn.execute(
        "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
        ("近单纠偏", correction["ref"], correction["detail"], ts),
    )


def rebuild_projection(conn) -> list[dict]:
    """确定性重放：以写闪单页灯为真源，重算投影桶并纠偏目标槽旁读。

    在调用方事务内执行（刷投影接口与回滚测试共用同一边界）。
    返回纠偏明细列表；对已收敛的库重放返回空列表（幂等）。
    """
    ts = now_iso()
    corrections: list[dict] = []

    orders = conn.execute(
        "SELECT * FROM flash_orders ORDER BY id"
    ).fetchall()

    # 每个 (板, 槽) 只有最新一张单有权驱动槽位旁读，旧单不再回写槽位
    latest_id_by_slot: dict[tuple[int, str], int] = {}
    for o in orders:
        latest_id_by_slot[(o["board_id"], o["target_slot"])] = o["id"]

    for o in orders:
        proj = conn.execute(
            "SELECT * FROM near_order_projection WHERE order_id=?", (o["id"],)
        ).fetchone()
        slot = _slot_side_read(conn, o["board_id"], o["target_slot"])
        exp_lamp = derive_lamp(o["status"])
        exp_in_flight = is_in_flight(o["status"])
        exp_slot_state = expected_slot_state(o["status"])
        is_latest = latest_id_by_slot[(o["board_id"], o["target_slot"])] == o["id"]

        # 第一步：仅最新单驱动目标槽旁读向页灯收敛（先纠槽，投影才能物化到纠正后的真值）
        if slot is not None and is_latest:
            if slot["write_state"] != exp_slot_state:
                conn.execute(
                    "UPDATE slots SET write_state=? WHERE id=?",
                    (exp_slot_state, slot["id"]),
                )
                correction = {
                    "ref": f"slot-{o['board_id']}-{o['target_slot']}",
                    "field": "目标槽旁读",
                    "before": slot["write_state"],
                    "after": exp_slot_state,
                    "detail": (
                        f"槽旁读向页灯收敛 board-{o['board_id']}/{o['target_slot']}："
                        f"{slot['write_state']} -> {exp_slot_state}（依 order-{o['id']} {o['status']}）"
                    ),
                }
                corrections.append(correction)
                _log_correction(conn, correction, ts)
            if slot["firmware_id"] != o["firmware_id"]:
                conn.execute(
                    "UPDATE slots SET firmware_id=? WHERE id=?",
                    (o["firmware_id"], slot["id"]),
                )
                correction = {
                    "ref": f"slot-{o['board_id']}-{o['target_slot']}",
                    "field": "目标槽固件",
                    "before": slot["firmware_id"],
                    "after": o["firmware_id"],
                    "detail": (
                        f"槽固件向写闪单收敛 board-{o['board_id']}/{o['target_slot']}："
                        f"fw-{slot['firmware_id']} -> fw-{o['firmware_id']}"
                    ),
                }
                corrections.append(correction)
                _log_correction(conn, correction, ts)

        # 第二步：重读已纠正的槽态，再评估并物化投影桶，保证单遍重放即收敛
        slot = _slot_side_read(conn, o["board_id"], o["target_slot"])
        live_slot_state = slot["write_state"] if slot else "无槽"
        proj_bad = (
            proj is None
            or proj["order_status"] != o["status"]
            or proj["lamp"] != exp_lamp
            or proj["in_flight"] != exp_in_flight
            or proj["source_version"] != o["version"]
            or proj["slot_state"] != live_slot_state
        )
        if proj_bad:
            before = None if proj is None else {
                "order_status": proj["order_status"],
                "lamp": proj["lamp"],
                "in_flight": proj["in_flight"],
                "source_version": proj["source_version"],
            }
            upsert_projection(conn, o, ts)
            correction = {
                "ref": f"order-{o['id']}",
                "field": "投影桶",
                "before": before,
                "after": {"order_status": o["status"], "lamp": exp_lamp,
                          "in_flight": exp_in_flight, "source_version": o["version"]},
                "detail": f"投影桶向页灯收敛 order-{o['id']}：{_brief(before)} -> {o['status']}/{exp_lamp}",
            }
            corrections.append(correction)
            _log_correction(conn, correction, ts)

    # 孤儿投影行（写闪单已不存在）不许残留成双账
    live_ids = {o["id"] for o in orders}
    for orphan in conn.execute("SELECT order_id FROM near_order_projection").fetchall():
        if orphan["order_id"] not in live_ids:
            conn.execute(
                "DELETE FROM near_order_projection WHERE order_id=?",
                (orphan["order_id"],),
            )
            correction = {
                "ref": f"order-{orphan['order_id']}",
                "field": "投影桶",
                "before": "孤儿行",
                "after": None,
                "detail": f"删除无主投影行 order-{orphan['order_id']}",
            }
            corrections.append(correction)
            _log_correction(conn, correction, ts)

    return corrections


def _brief(before) -> str:
    if not before:
        return "缺投影"
    return f"{before.get('order_status')}/{before.get('lamp')}"


def aligned_rows(conn, source: str = "页") -> list[dict]:
    """一次只读连接里给齐页灯、投影戳、槽旁读三路原始值与对读结论。

    source 只决定对外呈现听谁（页灯 or 投影戳），不改任何落库状态。
    """
    orders = conn.execute("SELECT * FROM flash_orders ORDER BY id DESC LIMIT 20").fetchall()
    latest_id_by_slot: dict[tuple[int, str], int] = {}
    for o in reversed(orders):
        latest_id_by_slot[(o["board_id"], o["target_slot"])] = o["id"]

    rows = []
    for o in orders:
        proj = conn.execute(
            "SELECT * FROM near_order_projection WHERE order_id=?", (o["id"],)
        ).fetchone()
        slot = _slot_side_read(conn, o["board_id"], o["target_slot"])
        board = conn.execute("SELECT name FROM boards WHERE id=?", (o["board_id"],)).fetchone()
        page_lamp = derive_lamp(o["status"])
        exp_slot_state = expected_slot_state(o["status"])
        slot_state = slot["write_state"] if slot else "无槽"

        proj_status = proj["order_status"] if proj else "缺投影"
        proj_lamp = proj["lamp"] if proj else "缺投影"
        # 投影桶是否忠于页灯（含投影戳版本不领先/不落后一拍）
        投影跟页 = bool(
            proj is not None
            and proj["order_status"] == o["status"]
            and proj["lamp"] == page_lamp
            and proj["in_flight"] == is_in_flight(o["status"])
            and proj["source_version"] == o["version"]
        )
        is_latest = latest_id_by_slot[(o["board_id"], o["target_slot"])] == o["id"]
        # 最新单还要求目标槽旁读跟页灯；旧单所在槽已被更新单接管，不要求槽态冻结
        槽跟页 = (slot is not None and slot_state == exp_slot_state
                  and slot["firmware_id"] == o["firmware_id"])
        三方一致 = 投影跟页 and (槽跟页 if is_latest else True)

        if source == "投影戳":
            shown_status, shown_lamp = proj_status, proj_lamp
        else:
            shown_status, shown_lamp = o["status"], page_lamp

        rows.append({
            "id": o["id"],
            "board_id": o["board_id"],
            "board_name": board["name"] if board else f"#{o['board_id']}",
            "target_slot": o["target_slot"],
            "firmware_id": o["firmware_id"],
            # 真源（页灯）
            "页状态": o["status"],
            "页灯": page_lamp,
            "页版本": o["version"],
            # 投影戳（物化桶）
            "投影状态": proj_status,
            "投影灯": proj_lamp,
            "投影戳版本": proj["version"] if proj else None,
            "投影源版本": proj["source_version"] if proj else None,
            # 目标槽旁读
            "槽旁读状态": slot_state,
            "槽固件": slot["firmware_id"] if slot else None,
            "是槽上最新单": is_latest,
            # 对读结论
            "投影跟页": 投影跟页,
            "槽跟页": 槽跟页,
            "三方一致": 三方一致,
            "听": source,
            "状态": shown_status,
            "灯": shown_lamp,
        })
    return rows

"""分叉与纠偏夹具：页灯/投影桶/槽旁读双账，全部由重放向页灯收敛。"""
from app.services import near_projection as near


def _create(client, board=1, slot="B", fw=1):
    r = client.post("/api/写闪单", json={"board_id": board, "target_slot": slot, "firmware_id": fw})
    assert r.status_code == 200, r.text
    return r.json()


def _row(client, oid, **params):
    snap = client.get("/api/校验", params=params).json()
    return next(r for r in snap["写闪近单"] if r["id"] == oid)


def test_手改写闪单状态灯_再刷投影_投影与槽向页灯收敛(client, raw_conn):
    """页写闪中→手工直接把页灯改成已完成（模拟人工订正页灯），投影仍在途。"""
    o = _create(client)
    # 手工只改页灯，投影桶与槽旁读不动，制造双账
    raw_conn.execute(
        "UPDATE flash_orders SET status=?, version=version+1 WHERE id=?",
        (near.ST_DONE, o["id"]),
    )
    raw_conn.commit()

    row = _row(client, o["id"])
    assert row["页状态"] == near.ST_DONE
    assert row["投影状态"] == near.ST_WRITING  # 投影还挂在途，双账
    assert row["投影跟页"] is False
    assert row["三方一致"] is False
    assert client.get("/api/校验").json()["近单分叉数"] == 1

    # 刷投影：重放向页灯收敛
    res = client.post("/api/校验/刷近单投影").json()
    assert res["纠偏条数"] >= 1
    row = _row(client, o["id"])
    assert row["投影状态"] == near.ST_DONE
    assert row["投影灯"] == "完好"
    assert row["投影源版本"] == row["页版本"]
    assert row["槽旁读状态"] == "完好"
    assert row["三方一致"] is True
    assert client.get("/api/校验").json()["近单全收敛"] is True


def test_页已失败_投影仍挂在途_重放摘除在途(client, raw_conn):
    o = _create(client)
    # 页灯直接置失败且升版，投影桶仍是在写闪中/在途
    raw_conn.execute(
        "UPDATE flash_orders SET status=?, version=version+1 WHERE id=?",
        (near.ST_FAILED, o["id"]),
    )
    raw_conn.commit()
    row = _row(client, o["id"])
    assert row["页灯"] == "失败" and row["投影灯"] == "在途"

    client.post("/api/校验/刷近单投影")
    conn = raw_conn
    proj = conn.execute(
        "SELECT lamp, in_flight, order_status FROM near_order_projection WHERE order_id=?",
        (o["id"],),
    ).fetchone()
    assert proj["order_status"] == near.ST_FAILED
    assert proj["lamp"] == "失败"
    assert proj["in_flight"] == 0  # 失败单不再挂在途
    slot = conn.execute(
        "SELECT write_state FROM slots WHERE board_id=1 AND slot_key='B'"
    ).fetchone()
    assert slot["write_state"] == "写败"


def test_先刷投影再收口_收口后仍收敛无残留(client):
    """先在在途态刷一次投影（零纠偏），随后正常收口。"""
    o = _create(client)
    assert client.post("/api/校验/刷近单投影").json()["纠偏条数"] == 0
    client.post(f"/api/写闪单/{o['id']}/收口", json={"outcome": "成功"})
    row = _row(client, o["id"])
    assert row["页状态"] == near.ST_DONE
    assert row["投影状态"] == near.ST_DONE
    assert row["投影源版本"] == row["页版本"]
    assert row["三方一致"] is True
    # 收口自带同事务物化，再刷也无纠偏
    assert client.post("/api/校验/刷近单投影").json()["纠偏条数"] == 0


def test_半截脏近单回滚_事务内重放随事务整体回滚(client, raw_conn):
    """模拟收口写到一半失败：页灯已改但事务回滚，投影桶与槽旁读不得留下脏桶。"""
    o = _create(client)
    conn = raw_conn
    # 显式开一个事务，制造半截写入后整体回滚
    conn.execute("BEGIN")
    conn.execute(
        "UPDATE flash_orders SET status=?, version=version+1 WHERE id=?",
        (near.ST_DONE, o["id"]),
    )
    conn.execute(
        "UPDATE slots SET write_state='完好' WHERE board_id=1 AND slot_key='B'"
    )
    order = conn.execute("SELECT * FROM flash_orders WHERE id=?", (o["id"],)).fetchone()
    near.upsert_projection(conn, order)  # 同一事务内的投影写入
    # 此时事务尚未提交，直接回滚
    conn.rollback()

    # 回滚后三路都停留在写闪中，没有半完成脏桶
    row = _row(client, o["id"])
    assert row["页状态"] == near.ST_WRITING
    assert row["投影状态"] == near.ST_WRITING
    assert row["槽旁读状态"] == near.ST_WRITING
    assert row["三方一致"] is True


def test_投影戳领先页灯一拍_当场纠偏向页灯回退(client, raw_conn):
    """投影桶被手改成领先页灯的状态（投影自说自话），重放必须打回页灯口径。"""
    o = _create(client)  # 页=写闪中(v1)
    # 手工让投影桶假装已完好、源版本虚高，制造投影领先
    raw_conn.execute(
        """
        UPDATE near_order_projection
        SET order_status=?, lamp=?, in_flight=0, source_version=99, version=version+1
        WHERE order_id=?
        """,
        (near.ST_DONE, "完好", o["id"]),
    )
    raw_conn.commit()
    row = _row(client, o["id"])
    assert row["页状态"] == near.ST_WRITING
    assert row["投影状态"] == near.ST_DONE  # 投影领先一拍
    assert row["投影跟页"] is False

    res = client.post("/api/校验/刷近单投影").json()
    assert res["纠偏条数"] >= 1
    row = _row(client, o["id"])
    # 投影被打回，跟随仍在写闪中的页灯；槽旁读也不得被投影带成完好
    assert row["投影状态"] == near.ST_WRITING
    assert row["投影灯"] == "在途"
    assert row["投影源版本"] == row["页版本"]
    assert row["槽旁读状态"] == near.ST_WRITING
    assert row["三方一致"] is True


def test_槽旁读脏_目标槽与固件随重放向写闪单收敛(client, raw_conn):
    o = _create(client)
    # 只把目标槽旁读改脏（投影桶与页灯仍一致），三路应判分叉并修槽
    raw_conn.execute(
        "UPDATE slots SET write_state='完好' WHERE board_id=1 AND slot_key='B'"
    )
    raw_conn.commit()
    row = _row(client, o["id"])
    assert row["槽跟页"] is False and row["三方一致"] is False
    client.post("/api/校验/刷近单投影")
    row = _row(client, o["id"])
    assert row["槽旁读状态"] == near.ST_WRITING
    assert row["槽固件"] == o["firmware_id"]
    assert row["三方一致"] is True


def test_孤儿投影行_重放删除不残留双账(client, raw_conn):
    o = _create(client)
    orphan_id = 987654  # 唯一 id，避免与其他用例残留冲突
    # 投影桶里混入一条没有写闪单的无主行（绕过 FK 模拟脏桶注入）
    raw_conn.execute("PRAGMA foreign_keys = OFF")
    raw_conn.execute(
        """
        INSERT INTO near_order_projection(
            order_id, board_id, target_slot, firmware_id, order_status, slot_state,
            lamp, in_flight, source_version, version, updated_at)
        VALUES (?, 1, 'A', 1, ?, '完好', '完好', 0, 1, 1, ?)
        """,
        (orphan_id, near.ST_DONE, "2026-01-01T00:00:00Z"),
    )
    raw_conn.commit()
    raw_conn.execute("PRAGMA foreign_keys = ON")
    res = client.post("/api/校验/刷近单投影").json()
    # 结束本连接的只读快照，确保能读到 HTTP 连接已提交的删除（WAL 隔离）
    raw_conn.execute("SELECT 1").fetchall()
    orphans = raw_conn.execute(
        "SELECT COUNT(*) AS c FROM near_order_projection WHERE order_id=?", (orphan_id,)
    ).fetchone()["c"]
    assert orphans == 0
    assert any(
        x["field"] == "投影桶" and x["before"] == "孤儿行" and "无主" in x["detail"]
        for x in res["纠偏明细"]
    )
    # 正常单的投影不受影响
    assert _row(client, o["id"])["三方一致"] is True


def test_纠偏留事件痕_可对读(client, raw_conn):
    o = _create(client)
    raw_conn.execute(
        "UPDATE flash_orders SET status=?, version=version+1 WHERE id=?",
        (near.ST_DONE, o["id"]),
    )
    raw_conn.commit()
    client.post("/api/校验/刷近单投影")
    ev = client.get("/api/事件").json()
    assert any(e["kind"] == "近单纠偏" and f"order-{o['id']}" in e["ref"] for e in ev)

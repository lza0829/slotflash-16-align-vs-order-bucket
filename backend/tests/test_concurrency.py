"""并发夹具：双人并发收口、收口与刷投影并发，最终三路必须收敛。"""
import threading
from concurrent.futures import ThreadPoolExecutor

from app.db import connect
from app.services import near_projection as near


def _create(client, board=1, slot="B", fw=1):
    r = client.post("/api/写闪单", json={"board_id": board, "target_slot": slot, "firmware_id": fw})
    assert r.status_code == 200, r.text
    return r.json()


def test_双人并发收口_只生效一次且幂等(client):
    o = _create(client)
    barrier = threading.Barrier(2)

    def close():
        barrier.wait()  # 尽量同时进入，制造真正竞争
        return client.post(f"/api/写闪单/{o['id']}/收口", json={"outcome": "成功"})

    with ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(lambda _: close(), range(2)))

    statuses = [r.json()["status"] for r in results]
    assert all(s == near.ST_DONE for s in statuses)
    # 页灯只升一版（v1 -> v2），并发收口没有二次改写
    conn = connect()
    try:
        order = conn.execute("SELECT status, version FROM flash_orders WHERE id=?", (o["id"],)).fetchone()
        proj = conn.execute(
            "SELECT order_status, source_version, in_flight FROM near_order_projection WHERE order_id=?",
            (o["id"],),
        ).fetchone()
        slot = conn.execute(
            "SELECT write_state FROM slots WHERE board_id=1 AND slot_key='B'"
        ).fetchone()
    finally:
        conn.close()
    assert order["status"] == near.ST_DONE and order["version"] == 2
    assert proj["order_status"] == near.ST_DONE
    assert proj["source_version"] == 2 and proj["in_flight"] == 0
    assert slot["write_state"] == "完好"


def test_收口与刷投影并发_无锁死且最终收敛(client):
    o = _create(client)
    errors = []

    def do_close():
        try:
            client.post(f"/api/写闪单/{o['id']}/收口", json={"outcome": "成功"})
        except Exception as e:  # noqa: BLE001
            errors.append(("close", repr(e)))

    def do_refresh():
        # 独立连接直接跑重放，模拟校验屏并发刷投影
        try:
            conn = connect()
            try:
                near.rebuild_projection(conn)
                conn.commit()
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001
            errors.append(("refresh", repr(e)))

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = []
        for _ in range(2):
            futs.append(ex.submit(do_close))
        for _ in range(4):
            futs.append(ex.submit(do_refresh))
        for f in futs:
            f.result(timeout=30)

    assert errors == [], f"并发出现锁/异常：{errors}"
    # 无论交叠顺序如何，最终重放一次必须零纠偏、三路收敛
    assert client.post("/api/校验/刷近单投影").json()["纠偏条数"] == 0
    row = next(r for r in client.get("/api/校验").json()["写闪近单"] if r["id"] == o["id"])
    assert row["页状态"] == near.ST_DONE
    assert row["投影状态"] == near.ST_DONE
    assert row["槽旁读状态"] == "完好"
    assert row["三方一致"] is True


def test_并发失败收口与刷投影_失败单不在途(client):
    o = _create(client)
    errors = []

    def fail_close():
        try:
            client.post(f"/api/写闪单/{o['id']}/收口", json={"outcome": "失败"})
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    def refresh():
        try:
            conn = connect()
            try:
                near.rebuild_projection(conn)
                conn.commit()
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    with ThreadPoolExecutor(max_workers=4) as ex:
        fs = [ex.submit(fail_close)] + [ex.submit(refresh) for _ in range(3)]
        for f in fs:
            f.result(timeout=30)
    assert errors == []
    conn = connect()
    try:
        proj = conn.execute(
            "SELECT lamp, in_flight FROM near_order_projection WHERE order_id=?", (o["id"],)
        ).fetchone()
    finally:
        conn.close()
    assert proj["lamp"] == "失败" and proj["in_flight"] == 0

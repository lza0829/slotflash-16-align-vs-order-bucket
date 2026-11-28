"""基础不变量：同事务物化、三路对读、可重放幂等、亮完好口径、失败不挂在途。"""
from app.db import connect
from app.services import near_projection as near


def _create(client, board=1, slot="B", fw=1):
    r = client.post("/api/写闪单", json={"board_id": board, "target_slot": slot, "firmware_id": fw})
    assert r.status_code == 200, r.text
    return r.json()


def test_开单即同事务物化_三路一致(client):
    o = _create(client)
    snap = client.get("/api/校验").json()
    row = next(r for r in snap["写闪近单"] if r["id"] == o["id"])
    # 页灯
    assert row["页状态"] == near.ST_WRITING
    assert row["页灯"] == "在途"
    # 投影桶已物化且忠于页灯（不是缺投影）
    assert row["投影状态"] == near.ST_WRITING
    assert row["投影灯"] == "在途"
    assert row["投影源版本"] == row["页版本"]
    assert row["投影跟页"] is True
    # 槽旁读同步在写闪中
    assert row["槽旁读状态"] == near.ST_WRITING
    assert row["三方一致"] is True
    assert snap["近单全收敛"] is True


def test_成功收口亮完好_口径严格(client):
    o = _create(client)
    r = client.post(f"/api/写闪单/{o['id']}/收口", json={"outcome": "成功"})
    assert r.json()["status"] == near.ST_DONE
    row = next(r for r in client.get("/api/校验").json()["写闪近单"] if r["id"] == o["id"])
    # 亮完好三条件齐备：单已完成 + 槽完好 + 槽固件一致
    assert row["页灯"] == "完好"
    assert row["槽旁读状态"] == "完好"
    assert row["槽固件"] == o["firmware_id"]
    assert row["三方一致"] is True


def test_失败收口_投影不挂在途(client):
    o = _create(client)
    r = client.post(f"/api/写闪单/{o['id']}/收口", json={"outcome": "失败"})
    assert r.json()["status"] == near.ST_FAILED
    row = next(r for r in client.get("/api/校验").json()["写闪近单"] if r["id"] == o["id"])
    assert row["页灯"] == "失败"
    assert row["投影灯"] == "失败"
    # 失败单不得挂在途
    conn = connect()
    try:
        proj = conn.execute(
            "SELECT in_flight, lamp FROM near_order_projection WHERE order_id=?", (o["id"],)
        ).fetchone()
    finally:
        conn.close()
    assert proj["in_flight"] == 0
    assert proj["lamp"] == "失败"
    # 槽旁读为写败而非完好
    assert row["槽旁读状态"] == "写败"
    assert row["三方一致"] is True


def test_重放幂等_收敛后再刷零纠偏(client):
    o = _create(client)
    client.post(f"/api/写闪单/{o['id']}/收口", json={"outcome": "成功"})
    first = client.post("/api/校验/刷近单投影").json()
    second = client.post("/api/校验/刷近单投影").json()
    assert first["纠偏条数"] == 0
    assert second["纠偏条数"] == 0


def test_听页与听投影戳_呈现可拆_真相唯一(client):
    o = _create(client)
    page = client.get("/api/校验", params={"听": "页"}).json()
    stamp = client.get("/api/校验", params={"听": "投影戳"}).json()
    rp = next(r for r in page["写闪近单"] if r["id"] == o["id"])
    rs = next(r for r in stamp["写闪近单"] if r["id"] == o["id"])
    # 正常路径两路呈现相同，但底层页灯与投影戳字段各自独立可对读
    assert rp["状态"] == rs["状态"] == near.ST_WRITING
    assert rp["听"] == "页" and rs["听"] == "投影戳"
    assert rp["页状态"] == rp["投影状态"]
    assert "近单口径" in page and page["近单口径"]["真源"] == "写闪单页状态灯"

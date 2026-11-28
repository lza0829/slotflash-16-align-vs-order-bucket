import os
import tempfile
from pathlib import Path

import pytest

# 每个测试会话使用独立临时库，绝不碰仓库数据
_tmp = tempfile.TemporaryDirectory()
_db = Path(_tmp.name) / "test_slotflash.db"
os.environ["SLOTFLASH_DB"] = str(_db)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.db import connect  # noqa: E402


@pytest.fixture()
def client():
    # 每个测试用例清空业务表后重新播种，保证隔离
    conn = connect()
    try:
        for t in (
            "near_order_projection",
            "events",
            "flash_orders",
            "slots",
            "boot_chain",
            "firmwares",
            "boards",
            "rollback_policy",
            "settings",
        ):
            conn.execute(f"DELETE FROM {t}")
        conn.commit()
    finally:
        conn.close()
    from app.seed import seed_if_empty

    seed_if_empty()
    conn = connect()
    try:
        from app.services import near_projection as near

        near.rebuild_projection(conn)
        conn.commit()
    finally:
        conn.close()
    return TestClient(app)


@pytest.fixture()
def raw_conn():
    """直连库的连接，供夹具手工篡改页灯/投影桶（模拟双账、脏桶）。"""
    conn = connect()
    yield conn
    conn.close()

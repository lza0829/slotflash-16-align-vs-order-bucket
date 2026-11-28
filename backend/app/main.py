from __future__ import annotations
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.config import PROJECT_NAME
from app.db import connect
from app.routers import align, boards, boot, firmwares, orders, policy, settings, slots
from app.seed import seed_if_empty
from app.services import near_projection as near

seed_if_empty()

# 启动重放：把既有写闪单确定性物化进近单投影桶（幂等，旧库升级同样收敛）
_conn = connect()
try:
    near.rebuild_projection(_conn)
    _conn.commit()
finally:
    _conn.close()

app = FastAPI(title=PROJECT_NAME)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
for mod in (firmwares, boards, slots, orders, boot, policy, align, settings):
    app.include_router(mod.router, prefix="/api")


@app.get("/api/健康")
def health_check():
    return {"产品": PROJECT_NAME, "状态": "正常"}

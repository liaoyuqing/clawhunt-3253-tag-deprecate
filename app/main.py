"""FastAPI 应用入口。"""

from __future__ import annotations

from fastapi import FastAPI
from sqlalchemy import text

from app.api import router
from app.db import engine, settings

app = FastAPI(
    title="会员空间平台 · 字典与标签中心（标签停用）",
    version="1.0.0",
    description="标签停用、停用前引用统计、既有引用保留与一键迁移的参考实现。",
)
app.include_router(router)


@app.get("/healthz")
def healthz() -> dict:
    """存活探针：同时校验数据库连通性。"""

    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return {"status": "ok", "schema": settings.schema}

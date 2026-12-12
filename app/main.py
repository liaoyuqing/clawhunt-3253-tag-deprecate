"""FastAPI 应用入口。"""

from __future__ import annotations

import os

from fastapi import FastAPI
from sqlalchemy import text

from app.api import router
from app.context import GATEWAY_SECRET_ENV
from app.db import engine, settings

APP_ENV_ENV = "APP_ENV"
DEFAULT_APP_ENV = "production"


def validate_startup() -> None:
    """生产环境默认 fail-closed：缺少网关联署密钥时拒绝启动。"""

    app_env = (os.environ.get(APP_ENV_ENV) or DEFAULT_APP_ENV).strip().lower()
    secret = (os.environ.get(GATEWAY_SECRET_ENV) or "").strip()
    if app_env == DEFAULT_APP_ENV and not secret:
        raise RuntimeError("GATEWAY_HMAC_SECRET required in production")


# 在创建应用对象之前执行，import app.main 即触发；开发/测试需显式设置 APP_ENV=dev/test。
validate_startup()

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

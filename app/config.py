"""运行时配置：连接参数只从环境变量读取，仓库内不保存任何口令。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from sqlalchemy.engine import URL

_REQUIRED = ("PG16_HOST", "PG16_PORT", "PG16_USER", "PG16_PASSWORD", "PG16_DB")
_DEFAULT_SCHEMA = "taxonomy_3253"


@dataclass(frozen=True)
class Settings:
    """解析后的运行参数；不携带明文口令。"""

    url: str
    schema: str
    user: str
    database: str


def load_settings() -> Settings:
    """按环境变量组装数据库连接；缺少变量时给出可读错误。"""

    schema = os.environ.get("PG16_SCHEMA") or _DEFAULT_SCHEMA
    override = os.environ.get("TAXONOMY_DATABASE_URL")
    if override:
        return Settings(url=override, schema=schema, user="", database="")
    missing = [name for name in _REQUIRED if not os.environ.get(name)]
    if missing:
        raise RuntimeError("缺少环境变量: " + ", ".join(missing) + "；请按 README 的 Environment 一节填写")
    database = os.environ["PG16_DB"]
    parts = {
        "drivername": "postgresql+psycopg",
        "username": os.environ["PG16_USER"],
        "password": os.environ["PG16_PASSWORD"],
        "host": os.environ["PG16_HOST"],
        "port": int(os.environ["PG16_PORT"]),
        "database": database,
    }
    dsn = URL.create(**parts).render_as_string(hide_password=False)
    return Settings(url=dsn, schema=schema, user=parts["username"], database=database)

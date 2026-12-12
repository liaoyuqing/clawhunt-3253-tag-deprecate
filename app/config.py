"""运行时配置：优先标准 libpq 环境变量，PG16_* 仅作向后兼容别名。"""

from __future__ import annotations

import os
from dataclasses import dataclass

from sqlalchemy.engine import URL

_LIBPQ = ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE")
_LEGACY = {
    "PGHOST": "PG16_HOST",
    "PGPORT": "PG16_PORT",
    "PGUSER": "PG16_USER",
    "PGPASSWORD": "PG16_PASSWORD",
    "PGDATABASE": "PG16_DB",
}
_DEFAULT_SCHEMA = "taxonomy_3253"


@dataclass(frozen=True)
class Settings:
    """解析后的运行参数；不携带明文口令。"""

    url: str
    schema: str
    user: str
    database: str


def _env(*names: str) -> str | None:
    """按优先级取第一个非空环境变量。"""

    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


def load_settings() -> Settings:
    """按环境变量组装数据库连接；缺少变量时给出可读错误。"""

    schema = _env("TAXONOMY_SCHEMA", "PG16_SCHEMA") or _DEFAULT_SCHEMA
    override = _env("DATABASE_URL", "TAXONOMY_DATABASE_URL")
    if override:
        return Settings(url=override, schema=schema, user="", database="")
    resolved: dict[str, str] = {}
    missing: list[str] = []
    for name in _LIBPQ:
        value = _env(name, _LEGACY[name])
        if value:
            resolved[name] = value
        else:
            missing.append(f"{name}（旧名 {_LEGACY[name]}）")
    if missing:
        raise RuntimeError(
            "缺少环境变量: "
            + ", ".join(missing)
            + "；请按 README 的 Environment 一节填写"
        )
    database = resolved["PGDATABASE"]
    parts = {
        "drivername": "postgresql+psycopg",
        "username": resolved["PGUSER"],
        "password": resolved["PGPASSWORD"],
        "host": resolved["PGHOST"],
        "port": int(resolved["PGPORT"]),
        "database": database,
    }
    dsn = URL.create(**parts).render_as_string(hide_password=False)
    return Settings(url=dsn, schema=schema, user=parts["username"], database=database)

"""测试夹具：真实 PostgreSQL 16 会话、每用例清库、TestClient；离线用例不需要数据库。"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

DB_ENV_VARS = ("PGHOST", "DATABASE_URL", "PG16_HOST", "TAXONOMY_DATABASE_URL")
# 测试进程必须显式声明非生产环境，否则 app.main 会按生产默认要求网关密钥。
os.environ.setdefault("APP_ENV", "test")
# 在导入 app.* 之前记录用户是否真的配置了数据库；离线用例不应要求任何环境变量，
# 但 app.config 在导入期就会校验 libpq 变量，因此这里只在未配置时写入占位值。
# 占位值不指向任何可达主机，不携带口令，也不会被需要 PostgreSQL 的用例使用。
_DB_ENV_PRESENT = any(os.environ.get(name) for name in DB_ENV_VARS)
if not _DB_ENV_PRESENT:
    os.environ.setdefault("PGHOST", "offline.invalid")
    os.environ.setdefault("PGPORT", "5432")
    os.environ.setdefault("PGUSER", "offline")
    os.environ.setdefault("PGPASSWORD", "offline")
    os.environ.setdefault("PGDATABASE", "offline")

from app.db import SessionLocal, engine
from app.main import app

TRUNCATE_SQL = "TRUNCATE TABLE taxonomy_tag_references, taxonomy_objects, taxonomy_tags CASCADE"


def _is_offline(node: pytest.Item) -> bool:
    """离线用例（SQLite）不需要真实数据库，也不应触发清库与迁移夹具。"""

    return node.get_closest_marker("offline") is not None


def _database_configured() -> bool:
    return _DB_ENV_PRESENT


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """非 offline 用例统一标记 pg；机器上没配数据库时自动 skip 而不是直接报连接错误。"""

    for item in items:
        if not _is_offline(item):
            item.add_marker(pytest.mark.pg)
    if _database_configured():
        return
    skip = pytest.mark.skip(reason="未配置 PGHOST/DATABASE_URL，跳过需要真实 PostgreSQL 16 的用例")
    for item in items:
        if not _is_offline(item):
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def migrated_schema(request: pytest.FixtureRequest) -> None:
    """迁移必须先于测试执行；整批都是 offline 用例时不连数据库。"""

    if not any(not _is_offline(item) for item in request.session.items):
        return
    with engine.connect() as connection:
        present = connection.execute(text("SELECT to_regclass('taxonomy_tags')")).scalar()
    if present is None:
        pytest.exit("数据库 schema 未迁移：请先运行 alembic upgrade head", returncode=2)


@pytest.fixture(autouse=True)
def clean_database(request: pytest.FixtureRequest):
    """每个用例前后清空三张表；offline 用例是独立内存库，不需要也不应清 PostgreSQL。"""

    if _is_offline(request.node):
        yield
        return
    with engine.begin() as connection:
        connection.execute(text(TRUNCATE_SQL))
    yield
    with engine.begin() as connection:
        connection.execute(text(TRUNCATE_SQL))


@pytest.fixture()
def client():
    """真实应用（非 mock）的同步测试客户端。"""

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def db_session():
    """直接读库用于断言落库结果。"""

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()

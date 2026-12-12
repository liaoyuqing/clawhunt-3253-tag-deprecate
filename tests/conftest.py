"""测试夹具：真实 PostgreSQL 16 会话、每用例清库、TestClient。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import SessionLocal, engine
from app.main import app

TRUNCATE_SQL = "TRUNCATE TABLE taxonomy_tag_references, taxonomy_objects, taxonomy_tags CASCADE"


@pytest.fixture(scope="session", autouse=True)
def migrated_schema() -> None:
    """迁移必须先于测试执行，否则给出明确提示而不是一堆表不存在。"""

    with engine.connect() as connection:
        present = connection.execute(text("SELECT to_regclass('taxonomy_tags')")).scalar()
    if present is None:
        pytest.exit("数据库 schema 未迁移：请先运行 alembic upgrade head", returncode=2)


@pytest.fixture(autouse=True)
def clean_database():
    """每个用例前后清空三张表，保证用例之间互不影响。"""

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

"""离线 SQLite + TestClient 共享夹具；不依赖真实 PostgreSQL。"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

# app.config 在导入时读取数据库地址；离线模式给不可达占位值，避免误连真实库。
for _name, _value in {
    "APP_ENV": "test",
    "PGHOST": "offline.invalid",
    "PGPORT": "5432",
    "PGUSER": "offline",
    "PGPASSWORD": "offline",
    "PGDATABASE": "offline",
}.items():
    os.environ.setdefault(_name, _value)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import DefaultClause

from app.db import get_session
from app.main import app
from app.models import Base, Tag, TagReference


def sqlite_engine():
    """内存 SQLite；把 now() 换成 CURRENT_TIMESTAMP，并重建部分唯一索引。"""

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in Base.metadata.tables.values():
        for column in table.columns:
            default = column.server_default
            if default is not None and "now()" in str(default.arg).lower():
                column.server_default = DefaultClause(text("CURRENT_TIMESTAMP"))
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP INDEX IF EXISTS uq_tag_references_active"))
        connection.execute(
            text(
                "CREATE UNIQUE INDEX uq_tag_references_active "
                "ON taxonomy_tag_references (tag_id, object_type, object_id) "
                "WHERE deleted_at IS NULL AND merged_into_id IS NULL"
            )
        )
    return engine


@contextmanager
def offline_client() -> Iterator[tuple[TestClient, sessionmaker[Session]]]:
    """启动 TestClient，并将 get_session 注入 SQLite 会话工厂。"""

    engine = sqlite_engine()
    testing_session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_session():
        session = testing_session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as client:
            yield client, testing_session
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def active_refs(
    session_factory: sessionmaker[Session],
    *,
    tag_id: str | None = None,
    object_id: str | None = None,
) -> list[TagReference]:
    """读取未软删引用；可按标签或对象过滤。"""

    statement = select(TagReference).where(
        TagReference.deleted_at.is_(None),
        TagReference.merged_into_id.is_(None),
    )
    if tag_id is not None:
        statement = statement.where(TagReference.tag_id == uuid.UUID(tag_id))
    if object_id is not None:
        statement = statement.where(TagReference.object_id == uuid.UUID(object_id))
    with session_factory() as session:
        return list(session.scalars(statement).all())


def active_ref_count(session_factory: sessionmaker[Session], **filters: str) -> int:
    """未软删引用计数；filters 与 active_refs 同名。"""

    statement = select(func.count()).select_from(TagReference).where(
        TagReference.deleted_at.is_(None),
        TagReference.merged_into_id.is_(None),
    )
    if "tag_id" in filters:
        statement = statement.where(TagReference.tag_id == uuid.UUID(filters["tag_id"]))
    if "object_id" in filters:
        statement = statement.where(TagReference.object_id == uuid.UUID(filters["object_id"]))
    with session_factory() as session:
        return int(session.scalar(statement) or 0)


def force_deprecated(session_factory: sessionmaker[Session], tag_id: str) -> None:
    """测试专用：绕过服务直接置 deprecated，用于构造 active 子标签场景。"""

    with session_factory() as session:
        tag = session.get(Tag, uuid.UUID(tag_id))
        assert tag is not None
        tag.status = "deprecated"
        tag.deprecated_at = datetime.now(timezone.utc)
        tag.deprecation_reason = "fixture"
        session.commit()

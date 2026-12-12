"""离线 API 测试：SQLite in-memory + FastAPI TestClient，无需 PostgreSQL 即可验证 AC1/AC2/AC3。

与真实 PostgreSQL 测试的分工：
- 本文件覆盖接口行为（409/422 分支、引用保留、org 头校验）与 DDL 语义的接口侧；
- tests/test_ac*.py 在真实 PG16 上覆盖事务、行锁与真实部分唯一索引；
- SQLite 会忽略 postgresql_where / postgresql_nulls_not_distinct，这是预期行为，DDL 本身由
  scripts/selfcheck_offline.py 用 PostgreSQL 方言编译断言。
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import DefaultClause

from app.db import get_session
from app.main import app
from app.models import Base, TagReference, TaggedObject
from tests.support import ORG_A, create_object, create_tag, deprecate, headers, migrate

pytestmark = pytest.mark.offline


def _sqlite_engine():
    """建一个内存 SQLite；把 PG 的 now() 默认值换成 SQLite 可接受的 CURRENT_TIMESTAMP。"""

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
    return engine


@pytest.fixture()
def offline_client():
    """注入 SQLite 会话的应用客户端；不触碰真实 PostgreSQL。"""

    engine = _sqlite_engine()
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


def _rows(session_factory, model) -> int:
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_ac1_new_object_rejects_deprecated_tag(offline_client) -> None:
    """AC1：停用后新建对象选用该标签 -> 422 tag_deprecated，且对象不落库。"""

    client, sessions = offline_client
    tag = create_tag(client, "停用后不可选")

    assert deprecate(client, tag["id"]).status_code == 200

    response = create_object(client, "试图复用停用标签", [tag["id"]])
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "tag_deprecated"
    assert _rows(sessions, TaggedObject) == 0
    assert _rows(sessions, TagReference) == 0


def test_ac2_existing_reference_kept_and_marked_deprecated(offline_client) -> None:
    """AC2：已有引用保留；对象详情里的标签带 deprecated=true。"""

    client, sessions = offline_client
    tag = create_tag(client, "已有引用")
    created = create_object(client, "已打标对象", [tag["id"]])
    assert created.status_code == 201, created.text

    assert deprecate(client, tag["id"]).status_code == 200

    detail = client.get(
        f"/api/taxonomy/objects/{created.json()['id']}", headers=headers()
    ).json()
    assert detail["tag_count"] == 1
    assert detail["deprecated_tag_count"] == 1
    assert detail["tags"][0]["id"] == tag["id"]
    assert detail["tags"][0]["status"] == "deprecated"
    assert detail["tags"][0]["deprecated"] is True
    assert _rows(sessions, TagReference) == 1


def test_ac3_active_child_blocks_deprecation(offline_client) -> None:
    """AC3：存在未处理子标签 -> 409 has_active_children；先停用子标签后可停用父标签。"""

    client, _ = offline_client
    parent = create_tag(client, "父标签")
    child = create_tag(client, "子标签", parent_id=parent["id"])

    blocked = deprecate(client, parent["id"])
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["code"] == "has_active_children"
    assert client.get(f"/api/taxonomy/tags/{parent['id']}", headers=headers()).json()["tag"][
        "status"
    ] == "active"

    assert deprecate(client, child["id"]).status_code == 200
    assert deprecate(client, parent["id"]).status_code == 200


def test_replacement_must_not_be_self(offline_client) -> None:
    """替代标签自指 -> 422 replacement_is_self。"""

    client, _ = offline_client
    tag = create_tag(client, "自指替代")

    response = deprecate(client, tag["id"], replacement_id=tag["id"])
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "replacement_is_self"


def test_missing_org_header_is_rejected_offline(offline_client) -> None:
    """缺少 X-Org-Id -> 400 org_required（不依赖数据库）。"""

    client, _ = offline_client
    response = client.get("/api/taxonomy/tags")
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "org_required"


def test_invalid_org_header_is_rejected_offline(offline_client) -> None:
    """X-Org-Id 非 UUID -> 400 invalid_org。"""

    client, _ = offline_client
    response = client.get("/api/taxonomy/tags", headers={"X-Org-Id": "not-a-uuid"})
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "invalid_org"

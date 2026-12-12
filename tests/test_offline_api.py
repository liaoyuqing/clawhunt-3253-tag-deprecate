"""离线 API 测试：SQLite in-memory + FastAPI TestClient，无需 PostgreSQL 即可验证 AC1/AC2/AC3。

与真实 PostgreSQL 测试的分工：
- 本文件覆盖接口行为（409/422 分支、停用后引用零变更、显式迁移、合并去重、
  事务回滚、org 头校验、FOR UPDATE 编译断言、网关 fail-closed 与签名）；
- tests/test_ac*.py 在真实 PG16 上覆盖事务、行锁与真实部分唯一索引；
- `NULLS NOT DISTINCT` 是 PostgreSQL 专有语义，SQLite 不支持：本文件把引用表的唯一索引显式
  重建为 SQLite 部分唯一索引（`WHERE deleted_at IS NULL`）来验证去重、
  合并保留行与历史行放行；PG 侧 DDL
  语义由 scripts/selfcheck_offline.py 用 PostgreSQL 方言编译断言，并由 tests/test_migration.py
  在真实 PG16 上覆盖。缺口是分层承认的，不是漏测。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import DefaultClause

from app.db import get_session
from app.main import app
from app.models import Base, Tag, TagReference, TaggedObject
from tests.support import (
    ACTOR,
    ORG_A,
    create_object,
    create_reference,
    create_tag,
    deprecate,
    headers,
    migrate,
    ok,
)

pytestmark = pytest.mark.offline

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _import_app(overrides: dict[str, str | None]) -> subprocess.CompletedProcess[str]:
    """在独立进程里 import app.main，避免失败污染本进程的模块缓存。"""

    env = os.environ.copy()
    for key in (
        "DATABASE_URL",
        "TAXONOMY_DATABASE_URL",
        "PG16_HOST",
        "PG16_PORT",
        "PG16_USER",
        "PG16_PASSWORD",
        "PG16_DB",
    ):
        env.pop(key, None)
    env.update(
        {
            "PGHOST": "offline.invalid",
            "PGPORT": "5432",
            "PGUSER": "offline",
            "PGPASSWORD": "offline",
            "PGDATABASE": "offline",
        }
    )
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return subprocess.run(
        [sys.executable, "-c", "import app.main; print('APP_IMPORT_OK')"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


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
    # SQLite 不认 postgresql_where：create_all 会退化成全表唯一索引，导致软删历史行无法重复插入。
    # 这里显式重建为真正的部分唯一索引，让离线用例验证的是与 PG 相同的去重条件。
    with engine.begin() as connection:
        connection.execute(text("DROP INDEX IF EXISTS uq_tag_references_active"))
        connection.execute(
            text(
                "CREATE UNIQUE INDEX uq_tag_references_active "
                "ON taxonomy_tag_references (tag_id, object_type, object_id) "
                "WHERE deleted_at IS NULL"
            )
        )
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


def _active_refs(session_factory, object_id: str) -> int:
    with session_factory() as session:
        return session.scalar(
            select(func.count())
            .select_from(TagReference)
            .where(
                TagReference.object_id == uuid.UUID(object_id),
                TagReference.deleted_at.is_(None),
            )
        )


def _force_deprecated(session_factory, tag_id: str) -> None:
    """测试专用：绕过服务直接改标签状态，用于构造迁移时的 active 子标签场景。"""

    with session_factory() as session:
        tag = session.get(Tag, uuid.UUID(tag_id))
        tag.status = "deprecated"
        tag.deprecated_at = datetime.now(timezone.utc)
        session.commit()


def _gateway_headers(
    secret: str,
    *,
    timestamp: int | None = None,
    signature: str | None = None,
    org: uuid.UUID = ORG_A,
) -> dict[str, str]:
    """构造网关联署头；timestamp 省略时取当前 Unix 秒。"""

    ts = int(time.time()) if timestamp is None else timestamp
    if signature is None:
        message = f"{org}:{ACTOR}:{ts}".encode("utf-8")
        signature = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return {
        **headers(org),
        "X-Gateway-Ts": str(ts),
        "X-Gateway-Signature": signature,
    }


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


def test_reference_binding_rejects_deprecated_tag(offline_client) -> None:
    """AC1 主路径：本单标签域的引用绑定也拒绝已停用标签，引用表零新增。"""

    client, sessions = offline_client
    tag = create_tag(client, "停用后不可绑定")
    object_id = str(uuid.uuid4())
    assert deprecate(client, tag["id"]).status_code == 200

    response = create_reference(client, tag["id"], object_id)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "tag_deprecated"
    assert [item["id"] for item in detail["tags"]] == [tag["id"]]
    assert _active_refs(sessions, object_id) == 0


def test_reference_binding_ok_for_active_tag(offline_client) -> None:
    """启用标签可以绑定引用，201 返回引用行。"""

    client, sessions = offline_client
    tag = create_tag(client, "启用标签")
    object_id = str(uuid.uuid4())

    response = create_reference(
        client, tag["id"], object_id, object_type="knowledge_article"
    )
    assert response.status_code == 201, response.text
    reference = response.json()["reference"]
    assert reference["tag_id"] == tag["id"]
    assert reference["object_type"] == "knowledge_article"
    assert reference["object_id"] == object_id
    assert _active_refs(sessions, object_id) == 1


def test_reference_binding_duplicate_409(offline_client) -> None:
    """同一标签重复绑定同一对象 -> 409 reference_exists，active 引用仍为 1。"""

    client, sessions = offline_client
    tag = create_tag(client, "唯一引用")
    object_id = str(uuid.uuid4())

    assert create_reference(client, tag["id"], object_id).status_code == 201
    duplicate = create_reference(client, tag["id"], object_id)
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"]["code"] == "reference_exists"
    assert _active_refs(sessions, object_id) == 1


def test_reference_binding_rejects_unknown_object_type(offline_client) -> None:
    """object_type 不在枚举内 -> 422 invalid_object_type，不落引用。"""

    client, sessions = offline_client
    tag = create_tag(client, "类型校验")
    object_id = str(uuid.uuid4())

    response = create_reference(
        client, tag["id"], object_id, object_type="unknown_entity"
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_object_type"
    assert _active_refs(sessions, object_id) == 0


def test_reference_binding_maps_race_integrity_error(monkeypatch) -> None:
    """并发插入由部分唯一索引兜底：IntegrityError 映射为 409 reference_exists。"""

    from app.schemas import ReferenceCreate
    from app.service import create_tag_reference

    class FakeResult:
        def scalar_one_or_none(self):
            return None

    class FakeSession:
        def execute(self, statement):
            return FakeResult()

        def add(self, instance):
            return None

        def commit(self):
            raise IntegrityError("duplicate", {}, Exception("duplicate"))

        def rollback(self):
            return None

    tag_id = uuid.uuid4()
    monkeypatch.setattr(
        "app.service.assert_tags_selectable", lambda *args, **kwargs: [SimpleNamespace(id=tag_id)]
    )
    ctx = SimpleNamespace(org_id=ORG_A, site_id=None, actor_id=ACTOR)
    with pytest.raises(HTTPException) as exc_info:
        create_tag_reference(
            FakeSession(),
            ctx,
            tag_id,
            ReferenceCreate(object_type="member_company", object_id=uuid.uuid4()),
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "reference_exists"
def test_deprecate_keeps_references(offline_client) -> None:
    """AC2：停用只改标签行，引用行与 tag_id 零变更；对象详情标 deprecated。"""

    client, sessions = offline_client
    tag = create_tag(client, "已有引用")
    created = create_object(client, "已打标对象", [tag["id"]])
    assert created.status_code == 201, created.text

    response = deprecate(client, tag["id"])
    assert response.status_code == 200, response.text
    assert response.json()["references_retained"] == 1
    assert response.json()["migration"]["required"] is True
    assert response.json()["migration"]["endpoint"].endswith(
        f"/tags/{tag['id']}/migrate-references"
    )
    assert response.json()["replacement_id"] is None

    detail = client.get(
        f"/api/taxonomy/objects/{created.json()['id']}", headers=headers()
    ).json()
    assert detail["tag_count"] == 1
    assert detail["deprecated_tag_count"] == 1
    assert detail["tags"][0]["id"] == tag["id"]
    assert detail["tags"][0]["status"] == "deprecated"
    assert detail["tags"][0]["deprecated"] is True
    assert _rows(sessions, TagReference) == 1
    with sessions() as session:
        row = session.execute(
            select(TagReference.tag_id).where(
                TagReference.object_id == uuid.UUID(created.json()["id"]),
                TagReference.deleted_at.is_(None),
            )
        ).scalar_one()
    assert str(row) == tag["id"]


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


def test_parent_with_deprecated_children_can_be_deprecated(offline_client) -> None:
    """AC3：deprecated 子标签已处理，不阻断父标签停用；默认响应只给迁移端点。"""

    client, _ = offline_client
    parent = create_tag(client, "父标签")
    child = create_tag(client, "已停用子标签", parent_id=parent["id"])
    assert deprecate(client, child["id"]).status_code == 200

    response = deprecate(client, parent["id"])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["references_retained"] == 0
    assert payload["migration"] == {
        "required": True,
        "endpoint": f"/api/taxonomy/tags/{parent['id']}/migrate-references",
    }
    assert payload["tag"]["status"] == "deprecated"
    assert payload["children"] == [
        {"id": child["id"], "name": child["name"], "status": "deprecated"}
    ]


def test_production_requires_gateway_secret() -> None:
    """默认 production 且无 GATEWAY_HMAC_SECRET 时，import 应用即失败（fail-closed）。"""

    result = _import_app({"APP_ENV": None, "GATEWAY_HMAC_SECRET": None})
    assert result.returncode != 0, result.stdout
    assert "GATEWAY_HMAC_SECRET required in production" in result.stderr


def test_dev_without_secret_allows() -> None:
    """显式 APP_ENV=dev 时才允许无密钥启动，供本地与离线测试使用。"""

    result = _import_app({"APP_ENV": "dev", "GATEWAY_HMAC_SECRET": None})
    assert result.returncode == 0, result.stderr
    assert "APP_IMPORT_OK" in result.stdout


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


def test_migrate_duplicate_merges(offline_client) -> None:
    """显式迁移去重：目标已引用同一对象时源行原样保留（merged=1，零写库）。"""

    client, sessions = offline_client
    keep = create_tag(client, "保留标签")
    retire = create_tag(client, "待停用标签")
    created = create_object(client, "双标签对象", [keep["id"], retire["id"]])
    assert created.status_code == 201, created.text
    object_id = created.json()["id"]
    assert _active_refs(sessions, object_id) == 2

    assert deprecate(client, retire["id"], replacement_id=keep["id"]).status_code == 200
    response = migrate(client, retire["id"], keep["id"])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["migration"]["moved"] == 0
    assert payload["migration"]["merged"] == 1
    assert payload["migration"]["migrated_references"] == 1
    assert _active_refs(sessions, object_id) == 2
    with sessions() as session:
        source_row = session.scalars(
            select(TagReference).where(TagReference.tag_id == uuid.UUID(retire["id"]))
        ).one()
        target_row = session.scalars(
            select(TagReference).where(TagReference.tag_id == uuid.UUID(keep["id"]))
        ).one()
    assert source_row.deleted_at is None
    assert source_row.tag_id == uuid.UUID(retire["id"])
    assert target_row.tag_id == uuid.UUID(keep["id"])
    assert _rows(sessions, TagReference) == 2, "合并不得增删引用行"
    source_stats = client.get(
        f"/api/taxonomy/tags/{retire['id']}/references", headers=headers()
    ).json()
    assert source_stats["total"] == 1
    assert source_stats["items"][0]["deprecated"] is True

    detail = client.get(f"/api/taxonomy/objects/{object_id}", headers=headers()).json()
    assert detail["tag_count"] == 2
    assert detail["deprecated_tag_count"] == 1
    assert {item["id"] for item in detail["tags"]} == {keep["id"], retire["id"]}


def test_reference_unique_index_is_partial(offline_client) -> None:
    """部分唯一索引：第二条 active 引用被拒；deleted 历史行放行。"""

    client, sessions = offline_client
    tag = create_tag(client, "唯一性标签")
    created = create_object(client, "唯一性对象", [tag["id"]])
    assert created.status_code == 201, created.text
    tag_id = uuid.UUID(tag["id"])
    object_id = uuid.UUID(created.json()["id"])

    with sessions() as session:
        session.add(
            TagReference(
                org_id=ORG_A,
                tag_id=tag_id,
                object_type="member_company",
                object_id=object_id,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()

    with sessions() as session:
        session.add(
            TagReference(
                org_id=ORG_A,
                tag_id=tag_id,
                object_type="member_company",
                object_id=object_id,
                deleted_at=datetime.now(timezone.utc),
            )
        )
        session.commit()

    assert _active_refs(sessions, str(object_id)) == 1
    assert _rows(sessions, TagReference) == 2


def test_failed_migration_rolls_back_migration(offline_client, monkeypatch) -> None:
    """迁移独立事务：迁移抛异常时标签保持 deprecated、引用不变。"""

    import app.service as service

    client, sessions = offline_client
    retire = create_tag(client, "回滚源标签")
    keep = create_tag(client, "回滚目标标签")
    created = create_object(client, "回滚对象", [retire["id"]])
    assert created.status_code == 201, created.text
    object_id = created.json()["id"]

    assert deprecate(client, retire["id"]).status_code == 200

    def boom(*args, **kwargs):
        raise RuntimeError("forced migration failure")

    monkeypatch.setattr(service, "_move_references", boom)
    with pytest.raises(RuntimeError):
        migrate(client, retire["id"], keep["id"])

    detail = client.get(
        f"/api/taxonomy/tags/{retire['id']}", headers=headers()
    ).json()["tag"]
    assert detail["status"] == "deprecated"
    assert detail["deprecated_at"] is not None
    assert detail["replacement_id"] is None
    assert _active_refs(sessions, object_id) == 1


def test_deprecate_with_replacement_keeps_references(offline_client) -> None:
    """停用带 replacement_id 也只记录建议：原引用保留，迁移端点需显式调用。"""

    client, sessions = offline_client
    keep = create_tag(client, "默认迁移目标")
    retire = create_tag(client, "默认迁移源")
    created = create_object(client, "默认迁移对象", [retire["id"]])
    assert created.status_code == 201, created.text
    object_id = created.json()["id"]

    response = deprecate(client, retire["id"], replacement_id=keep["id"])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["references_retained"] == 1
    assert payload["replacement_id"] == keep["id"]
    assert payload["migration"]["required"] is True
    assert payload["migration"]["endpoint"].endswith("/migrate-references")
    assert payload["tag"]["status"] == "deprecated"
    assert _active_refs(sessions, object_id) == 1
    keep_stats = client.get(
        f"/api/taxonomy/tags/{keep['id']}/references", headers=headers()
    ).json()
    assert keep_stats["total"] == 0
    detail = client.get(f"/api/taxonomy/objects/{object_id}", headers=headers()).json()
    assert [item["id"] for item in detail["tags"]] == [retire["id"]]
    assert detail["tags"][0]["deprecated"] is True


def test_deprecate_with_migrate_flag_moves_references(offline_client) -> None:
    """一键迁移：deprecate 同请求带 migrate_references=true，停用与移动同事务完成。"""

    client, sessions = offline_client
    keep = create_tag(client, "一键迁移目标")
    retire = create_tag(client, "一键迁移源")
    created = create_object(client, "一键迁移对象", [retire["id"]])
    assert created.status_code == 201, created.text
    object_id = created.json()["id"]

    response = deprecate(
        client, retire["id"], replacement_id=keep["id"], migrate=True
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["references_retained"] == 0
    assert payload["migration"]["moved"] == 1
    assert payload["migration"]["merged"] == 0
    assert payload["migration"]["migrated_references"] == 1
    assert payload["tag"]["replacement_id"] == keep["id"]
    assert _active_refs(sessions, object_id) == 1
    old_stats = client.get(
        f"/api/taxonomy/tags/{retire['id']}/references", headers=headers()
    ).json()
    assert old_stats["total"] == 0
    keep_stats = client.get(
        f"/api/taxonomy/tags/{keep['id']}/references", headers=headers()
    ).json()
    assert keep_stats["total"] == 1
    detail = client.get(f"/api/taxonomy/objects/{object_id}", headers=headers()).json()
    assert [item["id"] for item in detail["tags"]] == [keep["id"]]


def test_deprecate_migrate_flag_requires_replacement(offline_client) -> None:
    """migrate_references=true 但缺 replacement_id -> 400，标签与引用都不变。"""

    client, sessions = offline_client
    tag = create_tag(client, "一键迁移缺目标")
    created = create_object(client, "缺目标对象", [tag["id"]])
    assert created.status_code == 201, created.text
    object_id = created.json()["id"]

    response = deprecate(client, tag["id"], migrate=True)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "replacement_required"
    detail = client.get(f"/api/taxonomy/tags/{tag['id']}", headers=headers()).json()
    assert detail["tag"]["status"] == "active"
    assert _active_refs(sessions, object_id) == 1


def test_migrate_moves_references(offline_client) -> None:
    """显式迁移接口：停用后调用，moved=1，原标签引用清零、目标标签接管。"""

    client, sessions = offline_client
    keep = create_tag(client, "关闭迁移目标")
    retire = create_tag(client, "关闭迁移源")
    created = create_object(client, "保留原引用对象", [retire["id"]])
    assert created.status_code == 201, created.text
    object_id = created.json()["id"]

    assert deprecate(client, retire["id"]).status_code == 200
    payload = ok(migrate(client, retire["id"], keep["id"]))
    assert payload["migration"]["moved"] == 1
    assert payload["migration"]["merged"] == 0
    assert payload["migration"]["migrated_references"] == 1
    assert payload["tag"]["replacement_id"] == keep["id"]
    assert _active_refs(sessions, object_id) == 1
    keep_stats = client.get(
        f"/api/taxonomy/tags/{keep['id']}/references", headers=headers()
    ).json()
    assert keep_stats["total"] == 1
    old_stats = client.get(
        f"/api/taxonomy/tags/{retire['id']}/references", headers=headers()
    ).json()
    assert old_stats["total"] == 0
    detail = client.get(f"/api/taxonomy/objects/{object_id}", headers=headers()).json()
    assert [item["id"] for item in detail["tags"]] == [keep["id"]]


def test_migrate_requires_deprecated(offline_client) -> None:
    """显式迁移前标签必须已停用；仍 active 时返回 409 tag_not_deprecated。"""

    client, _ = offline_client
    active = create_tag(client, "仍在用标签")
    keep = create_tag(client, "迁移目标标签")
    response = migrate(client, active["id"], keep["id"])
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "tag_not_deprecated"
    detail = client.get(f"/api/taxonomy/tags/{active['id']}", headers=headers()).json()
    assert detail["tag"]["status"] == "active"


def test_migrate_requires_replacement_id(offline_client) -> None:
    """替代标签必填：只传空 JSON 返回 400 replacement_required，标签保持停用。"""

    client, _ = offline_client
    tag = create_tag(client, "缺少替代标签")
    assert deprecate(client, tag["id"]).status_code == 200
    response = client.post(
        f"/api/taxonomy/tags/{tag['id']}/migrate-references",
        json={},
        headers=headers(),
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "replacement_required"
    detail = client.get(f"/api/taxonomy/tags/{tag['id']}", headers=headers()).json()
    assert detail["tag"]["status"] == "deprecated"
    assert detail["tag"]["replacement_id"] is None


def test_migrate_active_children_returns_409(offline_client) -> None:
    """迁移也保护子标签：存在 active 子标签时返回 409 has_active_children。"""

    client, sessions = offline_client
    parent = create_tag(client, "迁移父标签")
    child = create_tag(client, "迁移子标签", parent_id=parent["id"])
    keep = create_tag(client, "迁移目标标签")
    _force_deprecated(sessions, parent["id"])

    response = migrate(client, parent["id"], keep["id"])
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "has_active_children"
    assert [item["id"] for item in detail["children"]] == [child["id"]]


def test_natural_key_dedup_moves_one_and_merges_one(offline_client) -> None:
    """判重用自然键：同一对象 merged=1，不同对象 moved=1，两者互不混淆。"""

    client, sessions = offline_client
    keep = create_tag(client, "自然键目标")
    retire = create_tag(client, "自然键源")
    both = create_object(client, "双标签对象", [keep["id"], retire["id"]])
    only_old = create_object(client, "仅源标签对象", [retire["id"]])
    assert both.status_code == 201, both.text
    assert only_old.status_code == 201, only_old.text
    both_id, only_old_id = both.json()["id"], only_old.json()["id"]

    assert deprecate(client, retire["id"]).status_code == 200
    response = migrate(client, retire["id"], keep["id"])
    assert response.status_code == 200, response.text
    migration = response.json()["migration"]
    assert migration["moved"] == 1
    assert migration["merged"] == 1
    assert migration["migrated_references"] == 2
    assert _active_refs(sessions, both_id) == 2
    assert _active_refs(sessions, only_old_id) == 1
    keep_stats = client.get(
        f"/api/taxonomy/tags/{keep['id']}/references", headers=headers()
    ).json()
    assert keep_stats["total"] == 2
    both_detail = client.get(f"/api/taxonomy/objects/{both_id}", headers=headers()).json()
    assert {item["id"] for item in both_detail["tags"]} == {keep["id"], retire["id"]}
    assert both_detail["deprecated_tag_count"] == 1
    only_old_detail = client.get(
        f"/api/taxonomy/objects/{only_old_id}", headers=headers()
    ).json()
    assert [item["id"] for item in only_old_detail["tags"]] == [keep["id"]]


def test_for_update_is_compiled_for_tag_and_children_queries() -> None:
    """离线编译断言：停用路径的标签行锁与子标签行锁 SQL 都含 FOR UPDATE。"""

    statements: list[str] = []

    class _EmptyResult:
        def scalar_one_or_none(self):
            return None

        def scalars(self):
            return self

        def all(self):
            return []

    class _CaptureSession:
        def execute(self, statement):
            statements.append(str(statement.compile(dialect=postgresql.dialect())))
            return _EmptyResult()

    import app.service as service

    session = _CaptureSession()
    with pytest.raises(HTTPException):
        service.get_tag(session, ORG_A, uuid.uuid4(), for_update=True)
    assert service._children(session, ORG_A, uuid.uuid4(), for_update=True) == []
    assert len(statements) == 2
    assert "FOR UPDATE" in statements[0], statements[0]
    assert "FOR UPDATE" in statements[1], statements[1]


def test_active_children_409_body_and_resolution_offline(offline_client) -> None:
    """AC3 离线路径：409 响应带 active 子标签列表；全部处理后可停用父标签。"""

    client, _ = offline_client
    parent = create_tag(client, "父标签")
    first = create_tag(client, "子标签甲", parent_id=parent["id"])
    second = create_tag(client, "子标签乙", parent_id=parent["id"])

    blocked = deprecate(client, parent["id"])
    assert blocked.status_code == 409, blocked.text
    detail = blocked.json()["detail"]
    assert detail["code"] == "has_active_children"
    assert {item["id"] for item in detail["children"]} == {first["id"], second["id"]}
    assert client.get(
        f"/api/taxonomy/tags/{parent['id']}", headers=headers()
    ).json()["tag"]["status"] == "active"

    assert deprecate(client, first["id"]).status_code == 200
    assert deprecate(client, second["id"]).status_code == 200
    resolved = deprecate(client, parent["id"])
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["tag"]["status"] == "deprecated"


class _LockProbeSession:
    """只实现 _set_lock_timeout 需要的 get_bind / execute。"""

    def __init__(self, dialect_name: str) -> None:
        self.dialect_name = dialect_name
        self.statements: list[str] = []

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name=self.dialect_name))

    def execute(self, statement) -> None:
        self.statements.append(str(statement))


def test_lock_timeout_sets_only_on_postgresql() -> None:
    """SET LOCAL 只在 PG 方言执行；SQLite 离线路径不执行。"""

    import app.service as service

    postgres = _LockProbeSession("postgresql")
    service._set_lock_timeout(postgres)  # type: ignore[arg-type]
    assert postgres.statements == ["SET LOCAL lock_timeout = '3000ms'"]

    sqlite = _LockProbeSession("sqlite")
    service._set_lock_timeout(sqlite)  # type: ignore[arg-type]
    assert sqlite.statements == []


def test_lock_timeout_maps_to_503_tag_locked(offline_client, monkeypatch) -> None:
    """API 层：锁等待超时 -> 503 tag_locked + retry_after_ms，不无限挂住。"""

    client, _ = offline_client
    tag = create_tag(client, "锁等待标签")

    import app.service as service

    def raise_lock_timeout(*args, **kwargs):
        raise OperationalError(
            "canceling statement due to lock timeout",
            {},
            Exception("lock timeout"),
        )

    monkeypatch.setattr(service, "get_tag", raise_lock_timeout)
    response = deprecate(client, tag["id"])
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "tag_locked"
    assert detail["retry_after_ms"] == 1000
    assert "稍后重试" in detail["message"]


def test_gateway_signature_accepts_valid_request(offline_client, monkeypatch) -> None:
    """配置 secret 后，正确签名（org:actor:ts、300s 内）允许写接口。"""

    monkeypatch.setenv("GATEWAY_HMAC_SECRET", "gateway-test-secret")
    client, _ = offline_client
    tag = create_tag(client, "网关联署标签")

    response = client.post(
        f"/api/taxonomy/tags/{tag['id']}/deprecate",
        json={"reason": "带网关联署停用"},
        headers=_gateway_headers("gateway-test-secret"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["tag"]["status"] == "deprecated"


def test_gateway_signature_rejects_wrong_signature(offline_client, monkeypatch) -> None:
    """配置 secret 后，错误签名返回 401 gateway_signature_invalid，标签保持不变。"""

    monkeypatch.setenv("GATEWAY_HMAC_SECRET", "gateway-test-secret")
    client, _ = offline_client
    tag = create_tag(client, "错误签名标签")

    bad = client.post(
        f"/api/taxonomy/tags/{tag['id']}/deprecate",
        json={"reason": "错误签名"},
        headers=_gateway_headers("gateway-test-secret", signature="0" * 64),
    )
    assert bad.status_code == 401, bad.text
    assert bad.json()["detail"]["code"] == "gateway_signature_invalid"

    missing = client.post(
        f"/api/taxonomy/tags/{tag['id']}/deprecate",
        json={"reason": "缺少签名"},
        headers=headers(),
    )
    assert missing.status_code == 401, missing.text
    assert missing.json()["detail"]["code"] == "gateway_signature_invalid"
    assert client.get(f"/api/taxonomy/tags/{tag['id']}", headers=headers()).json()["tag"][
        "status"
    ] == "active"

    # 另外两个写接口同样受网关联署保护。
    object_response = client.post(
        "/api/taxonomy/objects",
        json={"object_type": "member_company", "title": "越权对象", "tag_ids": []},
        headers=headers(),
    )
    assert object_response.status_code == 401, object_response.text
    migrate_response = client.post(
        f"/api/taxonomy/tags/{tag['id']}/migrate-references",
        json={"replacement_id": str(uuid.uuid4())},
        headers=headers(),
    )
    assert migrate_response.status_code == 401, migrate_response.text


def test_gateway_signature_rejects_expired_timestamp(offline_client, monkeypatch) -> None:
    """配置 secret 后，时间戳偏离超过 300 秒返回 401 gateway_signature_expired。"""

    monkeypatch.setenv("GATEWAY_HMAC_SECRET", "gateway-test-secret")
    client, _ = offline_client
    tag = create_tag(client, "过期签名标签")
    stale = int(time.time()) - 301

    response = client.post(
        f"/api/taxonomy/tags/{tag['id']}/deprecate",
        json={"reason": "过期签名"},
        headers=_gateway_headers("gateway-test-secret", timestamp=stale),
    )
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "gateway_signature_expired"


def test_gateway_signature_is_optional_when_secret_unset(offline_client, monkeypatch) -> None:
    """未配置 GATEWAY_HMAC_SECRET 时不校验网关联署，本地/测试可直接调用。"""

    monkeypatch.delenv("GATEWAY_HMAC_SECRET", raising=False)
    client, _ = offline_client
    tag = create_tag(client, "未配置签名标签")

    response = deprecate(client, tag["id"])
    assert response.status_code == 200, response.text
    assert response.json()["tag"]["status"] == "deprecated"

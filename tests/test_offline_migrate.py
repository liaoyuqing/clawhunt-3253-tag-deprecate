"""离线迁移测试：SQLite + TestClient 覆盖 moved/merged、400/409 与事务回滚。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, update

from app.models import TagReference
from tests.offline_support import (
    active_ref_count,
    active_refs,
    force_deprecated,
    offline_client as offline_client_context,
)
from tests.support import create_object, create_tag, deprecate, headers, migrate, ok

pytestmark = pytest.mark.offline


@pytest.fixture()
def offline_client():
    with offline_client_context() as pair:
        yield pair


def test_migrate_moves_references(offline_client) -> None:
    """moved：源标签两条引用全部改挂到目标标签。"""

    client, session_factory = offline_client
    source = create_tag(client, "源标签")
    target = create_tag(client, "目标标签")
    first = ok(create_object(client, "对象甲", [source["id"]]), 201)
    second = ok(create_object(client, "对象乙", [source["id"]]), 201)

    assert deprecate(client, source["id"]).status_code == 200
    body = ok(migrate(client, source["id"], target["id"]))
    assert body["migration"]["moved"] == 2
    assert body["migration"]["merged"] == 0
    assert active_ref_count(session_factory, tag_id=source["id"]) == 0
    assert active_ref_count(session_factory, tag_id=target["id"]) == 2
    assert {row.object_id for row in active_refs(session_factory, tag_id=target["id"])} == {
        uuid.UUID(first["id"]),
        uuid.UUID(second["id"]),
    }


def test_migrate_merge_keeps_source_row(offline_client) -> None:
    """merged：目标已有同一对象时源行原样保留，不改 tag_id、不软删、不写库。"""

    client, session_factory = offline_client
    source = create_tag(client, "源标签")
    target = create_tag(client, "目标标签")
    shared = ok(create_object(client, "共享对象", [source["id"], target["id"]]), 201)

    assert deprecate(client, source["id"]).status_code == 200
    body = ok(migrate(client, source["id"], target["id"]))
    assert body["migration"]["moved"] == 0
    assert body["migration"]["merged"] == 1
    assert active_ref_count(session_factory, tag_id=source["id"]) == 1
    assert active_ref_count(session_factory, tag_id=target["id"]) == 1
    assert active_refs(session_factory, tag_id=target["id"])[0].object_id == uuid.UUID(shared["id"])
    object_id = uuid.UUID(shared["id"])
    with session_factory() as session:
        source_row = session.scalars(
            select(TagReference).where(
                TagReference.tag_id == uuid.UUID(source["id"]),
                TagReference.object_id == object_id,
            )
        ).one()
        target_row = session.scalars(
            select(TagReference).where(
                TagReference.tag_id == uuid.UUID(target["id"]),
                TagReference.object_id == object_id,
            )
        ).one()
    assert source_row.deleted_at is None, "合并不得软删源行"
    assert source_row.tag_id == uuid.UUID(source["id"]), "合并不得改挂源行"
    assert target_row.deleted_at is None
    assert target_row.tag_id == uuid.UUID(target["id"])
    with session_factory() as session:
        assert len(session.scalars(select(TagReference)).all()) == 2, "合并不得增删引用行"
    source_stats = client.get(
        f"/api/taxonomy/tags/{source['id']}/references", headers=headers()
    ).json()
    assert source_stats["total"] == 1, "源行仍挂在旧标签上，读取时按旧标签状态标记 deprecated"
    assert source_stats["items"][0]["deprecated"] is True


def test_merge_conflict_not_unique_violation(offline_client) -> None:
    """合并路径不抛 IntegrityError：源行原样保留，目标 active 行各只一条。"""

    client, session_factory = offline_client
    source = create_tag(client, "冲突源标签")
    target = create_tag(client, "冲突目标标签")
    first = ok(create_object(client, "冲突对象甲", [source["id"], target["id"]]), 201)
    second = ok(create_object(client, "冲突对象乙", [source["id"], target["id"]]), 201)

    assert deprecate(client, source["id"]).status_code == 200
    body = ok(migrate(client, source["id"], target["id"]))
    assert body["migration"]["moved"] == 0
    assert body["migration"]["merged"] == 2
    assert active_ref_count(session_factory, tag_id=source["id"]) == 2
    assert active_ref_count(session_factory, tag_id=target["id"]) == 2
    with session_factory() as session:
        rows = list(session.scalars(select(TagReference)).all())
    assert len(rows) == 4
    assert len([row for row in rows if row.deleted_at is not None]) == 0
    assert {row.object_id for row in rows if row.tag_id == uuid.UUID(target["id"])} == {
        uuid.UUID(first["id"]),
        uuid.UUID(second["id"]),
    }


def test_migrate_requires_deprecated_tag(offline_client) -> None:
    """未停用标签调用迁移返回 409 tag_not_deprecated。"""

    client, _ = offline_client
    source = create_tag(client, "未停用标签")
    target = create_tag(client, "目标标签")
    response = migrate(client, source["id"], target["id"])
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "tag_not_deprecated"


def test_migrate_requires_replacement_id(offline_client) -> None:
    """已停用标签缺少 replacement_id 返回 400 replacement_required。"""

    client, _ = offline_client
    source = create_tag(client, "缺少替代标签")
    assert deprecate(client, source["id"]).status_code == 200
    response = client.post(
        f"/api/taxonomy/tags/{source['id']}/migrate-references",
        json={},
        headers=headers(),
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "replacement_required"


def test_migrate_rejects_active_children(offline_client) -> None:
    """已停用父标签仍有 active 子标签时迁移返回 409 has_active_children。"""

    client, session_factory = offline_client
    parent = create_tag(client, "父标签")
    child = create_tag(client, "子标签", parent_id=parent["id"])
    target = create_tag(client, "目标标签")
    force_deprecated(session_factory, parent["id"])

    response = migrate(client, parent["id"], target["id"])
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "has_active_children"
    assert [item["id"] for item in detail["children"]] == [child["id"]]


def test_failed_migration_rolls_back_reference_changes(offline_client, monkeypatch) -> None:
    """迁移中抛异常时事务回滚：引用保持 active，标签 replacement_id 不写入。"""

    client, session_factory = offline_client
    source = create_tag(client, "回滚源标签")
    target = create_tag(client, "回滚目标标签")
    obj = ok(create_object(client, "回滚对象", [source["id"]]), 201)
    assert deprecate(client, source["id"]).status_code == 200

    import app.service as service

    def mutate_then_fail(session, org_id, tag_id, replacement_id):
        session.execute(
            update(TagReference)
            .where(TagReference.tag_id == tag_id)
            .values(deleted_at=datetime.now(timezone.utc))
        )
        raise RuntimeError("injected migration failure")

    monkeypatch.setattr(service, "_move_references", mutate_then_fail)
    with pytest.raises(RuntimeError, match="injected migration failure"):
        migrate(client, source["id"], target["id"])

    assert active_ref_count(session_factory, tag_id=source["id"]) == 1
    assert active_refs(session_factory, tag_id=source["id"])[0].object_id == uuid.UUID(obj["id"])
    assert active_ref_count(session_factory, tag_id=target["id"]) == 0
    tag = client.get(f"/api/taxonomy/tags/{source['id']}", headers=headers()).json()["tag"]
    assert tag["replacement_id"] is None

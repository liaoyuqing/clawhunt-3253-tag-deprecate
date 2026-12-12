"""提供替代标签时的一键引用迁移。"""

from __future__ import annotations

from sqlalchemy import text

from tests.support import create_object, create_tag, deprecate, headers, migrate, ok


def test_migrate_references_after_deprecation(client, db_session):
    old = create_tag(client, "旧标签")
    new = create_tag(client, "新标签")
    objects = [ok(create_object(client, f"企业{i}", [old["id"]]), 201) for i in range(3)]
    ok(deprecate(client, old["id"], replacement_id=new["id"]))
    body = ok(migrate(client, old["id"], new["id"]))
    assert body["migration"]["moved"] == 3
    assert body["migration"]["merged"] == 0
    assert body["migration"]["migrated_references"] == 3
    assert body["tag"]["replacement_id"] == new["id"]
    old_stats = ok(client.get(f"/api/taxonomy/tags/{old['id']}/references", headers=headers()))
    new_stats = ok(client.get(f"/api/taxonomy/tags/{new['id']}/references", headers=headers()))
    assert old_stats["total"] == 0
    assert new_stats["total"] == 3
    detail = ok(client.get(f"/api/taxonomy/objects/{objects[0]['id']}", headers=headers()))
    assert [item["id"] for item in detail["tags"]] == [new["id"]]
    moved_rows = db_session.execute(
        text("SELECT count(*) FROM taxonomy_tag_references WHERE tag_id = :tag_id AND deleted_at IS NULL AND merged_into_id IS NULL"),
        {"tag_id": new["id"]},
    ).scalar()
    assert moved_rows == 3


def test_deprecation_keeps_references_until_explicit_migration(client):
    old = create_tag(client, "旧标签")
    new = create_tag(client, "新标签")
    ok(create_object(client, "企业甲", [old["id"]]), 201)
    ok(create_object(client, "企业乙", [old["id"]]), 201)
    body = ok(deprecate(client, old["id"], replacement_id=new["id"]))
    assert body["references_retained"] == 2
    assert body["migration"]["required"] is True
    old_stats = ok(client.get(f"/api/taxonomy/tags/{old['id']}/references", headers=headers()))
    new_stats = ok(client.get(f"/api/taxonomy/tags/{new['id']}/references", headers=headers()))
    assert old_stats["total"] == 2
    assert new_stats["total"] == 0
    moved = ok(migrate(client, old["id"], new["id"]))
    assert moved["migration"]["moved"] == 2
    assert moved["migration"]["migrated_references"] == 2
    old_after = ok(client.get(f"/api/taxonomy/tags/{old['id']}/references", headers=headers()))
    new_after = ok(client.get(f"/api/taxonomy/tags/{new['id']}/references", headers=headers()))
    assert old_after["total"] == 0
    assert new_after["total"] == 2


def test_migration_merges_duplicate_reference(client, db_session):
    old = create_tag(client, "旧标签")
    new = create_tag(client, "新标签")
    both = ok(create_object(client, "企业甲", [old["id"], new["id"]]), 201)
    only_old = ok(create_object(client, "企业乙", [old["id"]]), 201)
    ok(deprecate(client, old["id"], replacement_id=new["id"]))
    body = ok(migrate(client, old["id"], new["id"]))
    assert body["migration"]["moved"] == 1
    assert body["migration"]["merged"] == 1
    assert body["migration"]["migrated_references"] == 2
    both_detail = ok(client.get(f"/api/taxonomy/objects/{both['id']}", headers=headers()))
    only_old_detail = ok(client.get(f"/api/taxonomy/objects/{only_old['id']}", headers=headers()))
    assert [item["id"] for item in both_detail["tags"]] == [new["id"]]
    assert [item["id"] for item in only_old_detail["tags"]] == [new["id"]]
    active_new = db_session.execute(
        text("SELECT count(*) FROM taxonomy_tag_references WHERE tag_id = :tag_id AND deleted_at IS NULL AND merged_into_id IS NULL"),
        {"tag_id": new["id"]},
    ).scalar()
    assert active_new == 2
    merged_row = db_session.execute(
        text(
            "SELECT id, merged_into_id, deleted_at FROM taxonomy_tag_references "
            "WHERE tag_id = :tag_id AND object_id = :object_id"
        ),
        {"tag_id": old["id"], "object_id": both["id"]},
    ).mappings().one()
    target_row_id = db_session.execute(
        text(
            "SELECT id FROM taxonomy_tag_references "
            "WHERE tag_id = :tag_id AND object_id = :object_id "
            "AND deleted_at IS NULL AND merged_into_id IS NULL"
        ),
        {"tag_id": new["id"], "object_id": both["id"]},
    ).scalar_one()
    assert merged_row["deleted_at"] is None
    assert merged_row["merged_into_id"] == target_row_id


def test_migration_requires_deprecated_tag(client):
    active = create_tag(client, "仍在用标签")
    new = create_tag(client, "新标签")
    response = migrate(client, active["id"], new["id"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "tag_not_deprecated"


def test_migration_requires_active_replacement(client):
    old = create_tag(client, "旧标签")
    retired = create_tag(client, "也已停用标签")
    ok(deprecate(client, old["id"]))
    ok(deprecate(client, retired["id"]))
    response = migrate(client, old["id"], retired["id"])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "replacement_not_active"
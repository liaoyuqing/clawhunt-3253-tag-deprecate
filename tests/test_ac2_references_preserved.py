"""AC2：已有引用保留且返回 deprecated 标记。"""

from __future__ import annotations

from sqlalchemy import text

from tests.support import create_object, create_tag, deprecate, headers, ok


def reference_total(db_session, tag_id: str) -> int:
    return int(
        db_session.execute(
            text("SELECT count(*) FROM taxonomy_tag_references WHERE tag_id = :tag_id AND deleted_at IS NULL AND merged_into_id IS NULL"),
            {"tag_id": tag_id},
        ).scalar()
    )


def test_reference_statistics_before_deprecation(client):
    tag = create_tag(client, "商机标签")
    create_object(client, "企业甲", [tag["id"]])
    create_object(client, "企业乙", [tag["id"]])
    create_object(client, "知识库条目", [tag["id"]], object_type="knowledge_article")
    stats = ok(client.get(f"/api/taxonomy/tags/{tag['id']}/references", headers=headers()))
    assert stats["total"] == 3
    assert stats["by_object_type"] == [
        {"object_type": "member_company", "count": 2},
        {"object_type": "knowledge_article", "count": 1},
    ]
    assert stats["deprecated"] is False
    assert stats["can_deprecate"] is True
    assert stats["blockers"] == []
    assert len(stats["items"]) == 3
    assert stats["truncated"] is False
    assert all(item["deprecated"] is False for item in stats["items"])
    assert all(item["object_title"] for item in stats["items"])
    limited = ok(client.get(
        f"/api/taxonomy/tags/{tag['id']}/references?limit=2", headers=headers()
    ))
    assert limited["total"] == 3
    assert len(limited["items"]) == 2
    assert limited["truncated"] is True


def test_existing_references_survive_deprecation(client, db_session):
    tag = create_tag(client, "商机标签")
    obj = ok(create_object(client, "企业甲", [tag["id"]]), 201)
    before = reference_total(db_session, tag["id"])
    ok(deprecate(client, tag["id"], reason="标签体系合并"))
    after = reference_total(db_session, tag["id"])
    assert before == 1
    assert after == 1
    detail = ok(client.get(f"/api/taxonomy/objects/{obj['id']}", headers=headers()))
    assert detail["tag_count"] == 1
    assert detail["tags"][0]["id"] == tag["id"]
    assert detail["tags"][0]["status"] == "deprecated"
    assert detail["tags"][0]["deprecated"] is True
    assert detail["tags"][0]["deprecated_at"] is not None
    assert detail["tags"][0]["deprecation_reason"] == "标签体系合并"
    assert detail["deprecated_tag_count"] == 1


def test_reference_endpoint_marks_deprecated_after_deprecation(client):
    tag = create_tag(client, "商机标签")
    ok(create_object(client, "企业甲", [tag["id"]]), 201)
    ok(deprecate(client, tag["id"]))
    stats = ok(client.get(f"/api/taxonomy/tags/{tag['id']}/references", headers=headers()))
    assert stats["total"] == 1
    assert stats["deprecated"] is True
    assert stats["can_deprecate"] is False
    assert stats["items"][0]["deprecated"] is True
    assert stats["items"][0]["tag_status"] == "deprecated"
    codes = [blocker["code"] for blocker in stats["blockers"]]
    assert "tag_already_deprecated" in codes


def test_deprecation_reports_retained_and_migration_endpoint(client):
    tag = create_tag(client, "商机标签")
    ok(create_object(client, "企业甲", [tag["id"]]), 201)
    ok(create_object(client, "企业乙", [tag["id"]]), 201)
    body = ok(deprecate(client, tag["id"]))
    assert body["references_retained"] == 2
    assert body["replacement_id"] is None
    assert body["migration"]["required"] is True
    assert body["migration"]["endpoint"].endswith("/migrate-references")
    assert body["tag"]["deprecated"] is True


def test_deprecation_without_references_succeeds(client):
    tag = create_tag(client, "空标签")
    stats = ok(client.get(f"/api/taxonomy/tags/{tag['id']}/references", headers=headers()))
    assert stats["total"] == 0
    body = ok(deprecate(client, tag["id"]))
    assert body["references_retained"] == 0
    assert body["tag"]["status"] == "deprecated"
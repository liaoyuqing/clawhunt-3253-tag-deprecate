"""AC3：存在未处理子标签时停用返回 409。"""

from __future__ import annotations

from sqlalchemy import text

from tests.support import create_tag, deprecate, headers, ok


def test_parent_with_active_child_returns_409(client):
    parent = create_tag(client, "一级分类")
    child = create_tag(client, "二级分类", parent_id=parent["id"])
    response = deprecate(client, parent["id"])
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "has_active_children"
    assert [item["id"] for item in detail["children"]] == [child["id"]]


def test_parent_stays_active_after_409(client, db_session):
    parent = create_tag(client, "一级分类")
    create_tag(client, "二级分类", parent_id=parent["id"])
    assert deprecate(client, parent["id"]).status_code == 409
    row = db_session.execute(
        text("SELECT status, deprecated_at FROM taxonomy_tags WHERE id = :tag_id"),
        {"tag_id": parent["id"]},
    ).one()
    assert row[0] == "active"
    assert row[1] is None


def test_parent_can_be_deprecated_after_children_handled(client):
    parent = create_tag(client, "一级分类")
    child = create_tag(client, "二级分类", parent_id=parent["id"])
    ok(deprecate(client, child["id"]))
    body = ok(deprecate(client, parent["id"]))
    assert body["tag"]["status"] == "deprecated"


def test_soft_deleted_child_does_not_block(client, db_session):
    parent = create_tag(client, "一级分类")
    child = create_tag(client, "二级分类", parent_id=parent["id"])
    db_session.execute(
        text("UPDATE taxonomy_tags SET deleted_at = now() WHERE id = :tag_id"),
        {"tag_id": child["id"]},
    )
    db_session.commit()
    body = ok(deprecate(client, parent["id"]))
    assert body["tag"]["status"] == "deprecated"


def test_grandchild_blocks_grandparent(client):
    root = create_tag(client, "根分类")
    middle = create_tag(client, "中间分类", parent_id=root["id"])
    leaf = create_tag(client, "叶子分类", parent_id=middle["id"])
    assert deprecate(client, root["id"]).status_code == 409
    assert deprecate(client, middle["id"]).status_code == 409
    ok(deprecate(client, leaf["id"]))
    ok(deprecate(client, middle["id"]))
    body = ok(deprecate(client, root["id"]))
    assert body["tag"]["deprecated"] is True


def test_reference_stats_reports_active_children(client):
    parent = create_tag(client, "一级分类")
    child = create_tag(client, "二级分类", parent_id=parent["id"])
    stats = ok(client.get(f"/api/taxonomy/tags/{parent['id']}/references", headers=headers()))
    assert stats["active_children"] == 1
    assert stats["can_deprecate"] is False
    assert stats["children"][0]["id"] == child["id"]
    assert stats["blockers"][0]["code"] == "has_active_children"


def test_deprecated_parent_rejects_new_child(client):
    parent = create_tag(client, "一级分类")
    ok(deprecate(client, parent["id"]))
    response = client.post(
        "/api/taxonomy/tags",
        json={"name": "新子标签", "parent_id": parent["id"]},
        headers=headers(),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "parent_deprecated"

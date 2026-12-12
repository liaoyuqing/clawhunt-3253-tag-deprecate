"""AC1：停用后新建对象或绑定新引用选用该标签被拒绝。"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from tests.support import create_object, create_reference, create_tag, deprecate, headers, ok


def test_active_tag_can_be_selected(client):
    tag = create_tag(client, "产业资源")
    body = ok(create_object(client, "示例会员企业甲", [tag["id"]]), 201)
    assert body["tag_count"] == 1
    assert body["tags"][0]["id"] == tag["id"]
    assert body["tags"][0]["deprecated"] is False
    assert body["deprecated_tag_count"] == 0


def test_deprecated_tag_is_rejected_for_new_object(client):
    tag = create_tag(client, "待停用标签")
    ok(deprecate(client, tag["id"]))
    response = create_object(client, "新会员企业", [tag["id"]])
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "tag_deprecated"
    assert [item["id"] for item in detail["tags"]] == [tag["id"]]
    assert detail["tags"][0]["deprecated"] is True


def test_mixed_selection_is_rejected_and_names_offender(client):
    active = create_tag(client, "仍在用标签")
    deprecated = create_tag(client, "已停用标签")
    ok(deprecate(client, deprecated["id"]))
    response = create_object(client, "混合选择", [active["id"], deprecated["id"]])
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "tag_deprecated"
    assert [item["id"] for item in detail["tags"]] == [deprecated["id"]]


def test_rejected_selection_persists_nothing(client, db_session):
    tag = create_tag(client, "待停用标签")
    ok(deprecate(client, tag["id"]))
    create_object(client, "不应落库的对象", [tag["id"]])
    objects = db_session.execute(text("SELECT count(*) FROM taxonomy_objects")).scalar()
    references = db_session.execute(text("SELECT count(*) FROM taxonomy_tag_references")).scalar()
    assert objects == 0
    assert references == 0


def test_object_without_tags_is_still_allowed(client):
    body = ok(create_object(client, "无标签对象", []), 201)
    assert body["tag_count"] == 0
    assert body["tags"] == []


def test_unknown_tag_is_rejected(client):
    response = create_object(
        client,
        "未知标签",
        ["99999999-9999-4999-8999-999999999999"],
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unknown_tag"


def test_deprecated_tag_is_listed_with_flag(client):
    tag = create_tag(client, "待停用标签")
    ok(deprecate(client, tag["id"]))
    listing = ok(client.get("/api/taxonomy/tags?status=deprecated", headers=headers()))
    assert listing["count"] == 1
    assert listing["items"][0]["deprecated"] is True
    active_listing = ok(client.get("/api/taxonomy/tags?status=active", headers=headers()))
    assert active_listing["count"] == 0

def test_reference_binding_rejects_deprecated_tag(client, db_session):
    """AC1 主路径（真实 PG16）：标签停用后，引用绑定端点 422 且引用表零新增。"""

    tag = create_tag(client, "停用后不可绑定")
    ok(deprecate(client, tag["id"]))

    response = create_reference(client, tag["id"], str(uuid.uuid4()))
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "tag_deprecated"
    assert [item["id"] for item in detail["tags"]] == [tag["id"]]
    assert db_session.execute(text("SELECT count(*) FROM taxonomy_tag_references")).scalar() == 0

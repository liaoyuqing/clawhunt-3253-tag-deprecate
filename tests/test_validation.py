"""参数校验、租户隔离与幂等状态机。"""

from __future__ import annotations

import uuid

from tests.support import ORG_B, create_object, create_tag, deprecate, headers, ok


def test_deprecate_requires_reason(client):
    tag = create_tag(client, "待停用标签")
    response = client.post(f"/api/taxonomy/tags/{tag['id']}/deprecate", json={}, headers=headers())
    assert response.status_code == 422
    blank = client.post(
        f"/api/taxonomy/tags/{tag['id']}/deprecate",
        json={"reason": "   "},
        headers=headers(),
    )
    assert blank.status_code == 422


def test_deprecate_unknown_tag_returns_404(client):
    response = deprecate(client, "99999999-9999-4999-8999-999999999999")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "tag_not_found"


def test_second_deprecation_returns_409(client):
    tag = create_tag(client, "待停用标签")
    ok(deprecate(client, tag["id"]))
    response = deprecate(client, tag["id"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "tag_already_deprecated"
    assert response.json()["detail"]["deprecated_at"] is not None


def test_migration_requires_replacement_id(client):
    tag = create_tag(client, "待停用标签")
    ok(deprecate(client, tag["id"]))
    response = client.post(
        f"/api/taxonomy/tags/{tag['id']}/migrate-references",
        json={},
        headers=headers(),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "replacement_required"
    detail = ok(client.get(f"/api/taxonomy/tags/{tag['id']}", headers=headers()))
    assert detail["tag"]["status"] == "deprecated"


def test_replacement_cannot_be_self(client):
    tag = create_tag(client, "待停用标签")
    response = deprecate(client, tag["id"], replacement_id=tag["id"])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "replacement_is_self"


def test_replacement_must_be_active(client):
    old = create_tag(client, "待停用标签")
    retired = create_tag(client, "已停用替代标签")
    ok(deprecate(client, retired["id"]))
    response = deprecate(client, old["id"], replacement_id=retired["id"])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "replacement_not_active"


def test_tenant_isolation_hides_foreign_tag(client):
    tag = create_tag(client, "本组织标签")
    response = client.get(f"/api/taxonomy/tags/{tag['id']}", headers=headers(ORG_B))
    assert response.status_code == 404
    stats = client.get(f"/api/taxonomy/tags/{tag['id']}/references", headers=headers(ORG_B))
    assert stats.status_code == 404


def test_foreign_tag_cannot_be_selected(client):
    tag = create_tag(client, "本组织标签")
    response = create_object(client, "越权对象", [tag["id"]], org=ORG_B)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unknown_tag"


def test_duplicate_tag_name_is_rejected(client):
    create_tag(client, "重复名称")
    response = client.post("/api/taxonomy/tags", json={"name": "重复名称"}, headers=headers())
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "duplicate_tag_name"


def test_same_name_allowed_under_different_parents(client):
    first = create_tag(client, "父一")
    second = create_tag(client, "父二")
    create_tag(client, "子", parent_id=first["id"])
    child = create_tag(client, "子", parent_id=second["id"])
    assert child["parent_id"] == second["id"]


def test_healthz_reports_database(client):
    body = ok(client.get("/healthz"))
    assert body["status"] == "ok"
    assert body["schema"]


def test_missing_org_header_is_rejected(client):
    response = client.get("/api/taxonomy/tags?status=active")
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "org_required"


def test_invalid_org_header_is_rejected(client):
    response = client.get(
        "/api/taxonomy/tags?status=active",
        headers={"X-Org-Id": "not-a-uuid"},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_org"


def test_unknown_object_returns_404(client):
    response = client.get(f"/api/taxonomy/objects/{uuid.uuid4()}", headers=headers())
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "object_not_found"

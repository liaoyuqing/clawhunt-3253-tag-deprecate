"""共享常量与调用辅助。"""

from __future__ import annotations

import uuid
from typing import Any

from httpx import Client, Response

ORG_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORG_B = uuid.UUID("22222222-2222-4222-8222-222222222222")
SITE_A = uuid.UUID("33333333-3333-4333-8333-333333333333")
ACTOR = uuid.UUID("44444444-4444-4444-8444-444444444444")


def headers(org: uuid.UUID = ORG_A, site: uuid.UUID = SITE_A) -> dict[str, str]:
    return {"X-Org-Id": str(org), "X-Site-Id": str(site), "X-Actor-Id": str(ACTOR)}


def create_tag(
    client: Client,
    name: str,
    *,
    parent_id: str | None = None,
    org: uuid.UUID = ORG_A,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": name}
    if parent_id is not None:
        payload["parent_id"] = parent_id
    response = client.post("/api/taxonomy/tags", json=payload, headers=headers(org))
    assert response.status_code == 201, response.text
    return response.json()["tag"]


def deprecate(
    client: Client,
    tag_id: str,
    *,
    reason: str = "归并到新标签",
    replacement_id: str | None = None,
    migrate: bool | None = None,
    org: uuid.UUID = ORG_A,
) -> Response:
    payload: dict[str, Any] = {"reason": reason}
    if replacement_id is not None:
        payload["replacement_id"] = replacement_id
    if migrate is not None:
        payload["migrate_references"] = migrate
    return client.post(
        f"/api/taxonomy/tags/{tag_id}/deprecate", json=payload, headers=headers(org)
    )


def create_object(
    client: Client,
    title: str,
    tag_ids: list[str],
    *,
    object_type: str = "member_company",
    org: uuid.UUID = ORG_A,
) -> Response:
    return client.post(
        "/api/taxonomy/objects",
        json={
            "object_type": object_type,
            "title": title,
            "tag_ids": [str(tag_id) for tag_id in tag_ids],
        },
        headers=headers(org),
    )


def migrate(client: Client, tag_id: str, replacement_id: str, org: uuid.UUID = ORG_A) -> Response:
    return client.post(
        f"/api/taxonomy/tags/{tag_id}/migrate-references",
        json={"replacement_id": replacement_id},
        headers=headers(org),
    )


def create_reference(
    client: Client,
    tag_id: str,
    object_id: str,
    *,
    object_type: str = "member_company",
    org: uuid.UUID = ORG_A,
) -> Response:
    return client.post(
        f"/api/taxonomy/tags/{tag_id}/references",
        json={"object_type": object_type, "object_id": object_id},
        headers=headers(org),
    )


def ok(response: Response, expected: int = 200) -> dict[str, Any]:
    assert response.status_code == expected, response.text
    return response.json()

"""请求上下文：组织 / 站点 / 操作人由网关注入的请求头携带。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Header


@dataclass(frozen=True)
class RequestContext:
    """一次请求的租户与操作人信息。"""

    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    actor_id: uuid.UUID | None = None


def request_context(
    x_org_id: uuid.UUID = Header(alias="X-Org-Id"),
    x_site_id: uuid.UUID | None = Header(default=None, alias="X-Site-Id"),
    x_actor_id: uuid.UUID | None = Header(default=None, alias="X-Actor-Id"),
) -> RequestContext:
    """从请求头解析上下文；X-Org-Id 必填。"""

    return RequestContext(org_id=x_org_id, site_id=x_site_id, actor_id=x_actor_id)

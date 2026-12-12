"""请求上下文：组织 / 站点 / 操作人由网关注入的请求头携带。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Header, HTTPException


@dataclass(frozen=True)
class RequestContext:
    """一次请求的租户与操作人信息。"""

    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    actor_id: uuid.UUID | None = None


def _bad_request(code: str, message: str) -> HTTPException:
    """请求头校验失败：统一返回 400 + 稳定错误码。"""

    return HTTPException(status_code=400, detail={"code": code, "message": message})


def _parse_uuid(value: str | None, *, label: str, code: str) -> uuid.UUID | None:
    """把请求头解析成 UUID；缺省返回 None，格式非法返回 400。"""

    if value is None or not value.strip():
        return None
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        raise _bad_request(code, f"{label} 不是合法的 UUID") from None


def request_context(
    x_org_id: str | None = Header(default=None, alias="X-Org-Id"),
    x_site_id: str | None = Header(default=None, alias="X-Site-Id"),
    x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
) -> RequestContext:
    """从请求头解析上下文：X-Org-Id 必填且必须是 UUID（400 org_required / invalid_org）。"""

    if x_org_id is None or not x_org_id.strip():
        raise _bad_request("org_required", "缺少 X-Org-Id 请求头，无法确定租户")
    org_id = _parse_uuid(x_org_id, label="X-Org-Id", code="invalid_org")
    assert org_id is not None  # 上面已保证非空
    site_id = _parse_uuid(x_site_id, label="X-Site-Id", code="invalid_site")
    actor_id = _parse_uuid(x_actor_id, label="X-Actor-Id", code="invalid_actor")
    return RequestContext(org_id=org_id, site_id=site_id, actor_id=actor_id)

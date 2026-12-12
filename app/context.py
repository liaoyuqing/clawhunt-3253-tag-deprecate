"""请求上下文：组织 / 站点 / 操作人由网关注入的请求头携带。"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
import uuid
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException

GATEWAY_SECRET_ENV = "GATEWAY_HMAC_SECRET"
GATEWAY_MAX_SKEW_SECONDS = 300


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


def _signature_error(code: str, message: str) -> HTTPException:
    """网关联署失败：401 + 稳定错误码，不泄露密钥或期望签名。"""

    return HTTPException(status_code=401, detail={"code": code, "message": message})


def write_context(
    ctx: RequestContext = Depends(request_context),
    x_gateway_ts: str | None = Header(default=None, alias="X-Gateway-Ts"),
    x_gateway_signature: str | None = Header(default=None, alias="X-Gateway-Signature"),
) -> RequestContext:
    """写接口上下文：配置 GATEWAY_HMAC_SECRET 时强制校验网关联署。

    签名串为 ``org_id:actor_id:ts``（ts 为 Unix 秒），签名是 HMAC-SHA256 的
    十六进制小写串；时间戳偏离当前时间超过 300 秒即拒绝。未配置 secret 时
    保持本地/测试直接可用，不要求额外请求头。
    """

    secret = os.environ.get(GATEWAY_SECRET_ENV)
    if not secret:
        return ctx
    if not x_gateway_ts or not x_gateway_signature:
        raise _signature_error("gateway_signature_invalid", "缺少网关联署请求头")
    try:
        timestamp = int(x_gateway_ts)
    except ValueError:
        raise _signature_error("gateway_signature_invalid", "网关联署时间戳不合法") from None
    if abs(int(time.time()) - timestamp) > GATEWAY_MAX_SKEW_SECONDS:
        raise _signature_error("gateway_signature_expired", "网关联署已过期，请重新发起请求")
    actor = str(ctx.actor_id) if ctx.actor_id is not None else ""
    message = f"{ctx.org_id}:{actor}:{timestamp}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_gateway_signature.strip().lower()):
        raise _signature_error("gateway_signature_invalid", "网关联署校验失败")
    return ctx

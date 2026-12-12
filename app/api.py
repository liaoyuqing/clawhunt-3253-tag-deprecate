"""HTTP 路由：标签停用、引用统计、引用迁移与被标记对象。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import service
from app.context import RequestContext, request_context, write_context
from app.db import get_session
from app.schemas import (
    DeprecateRequest,
    MigrateReferencesRequest,
    ObjectCreate,
    ReferenceCreate,
    TagCreate,
)

router = APIRouter(prefix="/api/taxonomy", tags=["taxonomy"])


@router.post("/tags", status_code=201)
def create_tag(
    payload: TagCreate,
    ctx: RequestContext = Depends(request_context),
    session: Session = Depends(get_session),
) -> dict:
    """新建标签（同一父节点下名称唯一）。"""

    tag = service.create_tag(session, ctx, payload)
    return {"tag": service.tag_view(tag)}


@router.get("/tags")
def list_tags(
    status: str | None = Query(default=None, pattern="^(active|deprecated)$"),
    parent_id: uuid.UUID | None = None,
    ctx: RequestContext = Depends(request_context),
    session: Session = Depends(get_session),
) -> dict:
    """按状态 / 父节点筛选标签。"""

    return service.list_tags(session, ctx.org_id, status=status, parent_id=parent_id)


@router.get("/tags/{tag_id}")
def get_tag(
    tag_id: uuid.UUID,
    ctx: RequestContext = Depends(request_context),
    session: Session = Depends(get_session),
) -> dict:
    """标签详情（含停用标记与替代标签）。"""

    return {"tag": service.tag_view(service.get_tag(session, ctx.org_id, tag_id))}


@router.get("/tags/{tag_id}/references")
def get_tag_references(
    tag_id: uuid.UUID,
    limit: int = Query(default=20, ge=1, le=100),
    ctx: RequestContext = Depends(request_context),
    session: Session = Depends(get_session),
) -> dict:
    """停用前引用统计：总数、分组、样例行（可用 limit 截断）与阻断项。"""

    return service.reference_stats(session, ctx.org_id, tag_id, limit=limit)


@router.post("/tags/{tag_id}/references", status_code=201)
def create_tag_reference(
    tag_id: uuid.UUID,
    payload: ReferenceCreate,
    ctx: RequestContext = Depends(write_context),
    session: Session = Depends(get_session),
) -> dict:
    """给标签绑定对象引用；已停用标签返回 422 tag_deprecated。"""

    return {"reference": service.create_tag_reference(session, ctx, tag_id, payload)}


@router.post("/tags/{tag_id}/deprecate")
def deprecate_tag(
    tag_id: uuid.UUID,
    payload: DeprecateRequest,
    ctx: RequestContext = Depends(write_context),
    session: Session = Depends(get_session),
) -> dict:
    """停用标签；有未停用子标签时返回 409。默认只停用、引用行零变更；migrate_references=true 且带 replacement_id 时同请求迁移。"""

    return service.deprecate_tag(session, ctx, tag_id, payload)


@router.post("/tags/{tag_id}/migrate-references")
def migrate_references(
    tag_id: uuid.UUID,
    payload: MigrateReferencesRequest,
    ctx: RequestContext = Depends(write_context),
    session: Session = Depends(get_session),
) -> dict:
    """把已停用标签的既有引用一键迁到替代标签。"""

    return service.migrate_references(session, ctx, tag_id, payload.replacement_id)


@router.post("/objects", status_code=201)
def create_object(
    payload: ObjectCreate,
    ctx: RequestContext = Depends(write_context),
    session: Session = Depends(get_session),
) -> dict:
    """新建对象并选用标签；已停用标签会被拒绝（422）。"""

    return service.create_tagged_object(session, ctx, payload)


@router.get("/objects")
def list_objects(
    object_type: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    ctx: RequestContext = Depends(request_context),
    session: Session = Depends(get_session),
) -> dict:
    """对象列表（按创建时间倒序，最多 100 条）。"""

    return service.list_objects(session, ctx.org_id, object_type=object_type, limit=limit)


@router.get("/objects/{object_id}")
def get_object(
    object_id: uuid.UUID,
    ctx: RequestContext = Depends(request_context),
    session: Session = Depends(get_session),
) -> dict:
    """对象详情；既有引用的标签返回 deprecated 标记。"""

    return service.get_tagged_object(session, ctx.org_id, object_id)

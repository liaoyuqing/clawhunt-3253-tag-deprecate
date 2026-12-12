"""标签停用、引用统计与引用迁移的领域逻辑。"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from functools import wraps
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.context import RequestContext
from app.models import Tag, TaggedObject, TagReference
from app.schemas import DeprecateRequest, ObjectCreate, ReferenceCreate, TagCreate

MAX_REFERENCES_IN_STATS = 20
# 引用行迁移按批 UPDATE，避免单条 SQL 的 IN 参数过多。
BATCH_SIZE = 500
# 引用绑定的对象类型必须是本标签中心认识的枚举；未知类型返回 422 invalid_object_type。
ALLOWED_OBJECT_TYPES = frozenset({"member_company", "knowledge_article"})

# 错误码 -> HTTP 状态：路由与纯逻辑共用，离线自检直接断言这张表。
ERROR_STATUS: dict[str, int] = {
    "org_required": 400,
    "invalid_org": 400,
    "invalid_site": 400,
    "invalid_actor": 400,
    "tag_not_found": 404,
    "object_not_found": 404,
    "tag_already_deprecated": 409,
    "has_active_children": 409,
    "tag_not_deprecated": 409,
    "parent_deprecated": 409,
    "duplicate_tag_name": 409,
    "tag_deprecated": 422,
    "unknown_tag": 422,
    "reference_exists": 409,
    "invalid_object_type": 422,
    "replacement_is_self": 422,
    "replacement_not_active": 422,
    "replacement_required": 400,
    "tag_locked": 503,
}

MESSAGES: dict[str, str] = {
    "tag_already_deprecated": "标签已停用",
    "has_active_children": "存在未停用的子标签，请先处理子标签",
    "replacement_is_self": "替代标签不能是标签自身",
    "replacement_not_active": "替代标签必须处于启用状态",
    "replacement_required": "迁移引用时必须提供替代标签",
    "reference_exists": "该标签已引用此对象",
    "invalid_object_type": "object_type 不在允许的枚举内",
    "tag_locked": "标签正被其他操作占用，请稍后重试",
}


def evaluate_deprecation(
    *,
    tag_status: str,
    has_active_children: bool,
    replacement_id: uuid.UUID | None,
    tag_id: uuid.UUID,
) -> str | None:
    """纯函数：停用前不依赖数据库的校验顺序，返回错误码（None 表示继续）。"""

    if tag_status == "deprecated":
        return "tag_already_deprecated"
    if has_active_children:
        return "has_active_children"
    if replacement_id is not None:
        if replacement_id == tag_id:
            return "replacement_is_self"
    return None


def evaluate_replacement(*, replacement_status: str | None) -> str | None:
    """纯函数：替代标签状态校验；未指定替代标签时直接通过。"""

    if replacement_status is None:
        return None
    if replacement_status != "active":
        return "replacement_not_active"
    return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _fail(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    detail: dict[str, Any] = {"code": code, "message": message}
    detail.update(extra)
    return HTTPException(status_code=status_code, detail=detail)


LOCK_WAIT_MS = 3000
LOCK_TIMEOUT_SQL = f"SET LOCAL lock_timeout = '{LOCK_WAIT_MS}ms'"


def _set_lock_timeout(session: Session) -> None:
    """仅 PostgreSQL 设置当前事务的锁等待上限；SQLite 离线路径直接跳过。"""

    if session.get_bind().dialect.name == "postgresql":
        session.execute(text(LOCK_TIMEOUT_SQL))


def _is_lock_timeout(exc: OperationalError) -> bool:
    """识别 PG lock_timeout（55P03）与驱动文本，其他 OperationalError 不吞。"""

    pgcode = getattr(getattr(exc, "orig", None), "pgcode", None)
    message = str(exc).lower()
    return pgcode == "55P03" or "lock timeout" in message or "canceling statement" in message


def _lock_timeout_guard(func: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """给停用 / 迁移入口统一加 3s 锁等待；超时快速失败为 503 tag_locked。"""

    @wraps(func)
    def wrapped(session: Session, *args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            _set_lock_timeout(session)
            return func(session, *args, **kwargs)
        except OperationalError as exc:
            if _is_lock_timeout(exc):
                raise _fail(
                    503,
                    "tag_locked",
                    MESSAGES["tag_locked"],
                    retry_after_ms=1000,
                ) from exc
            raise

    return wrapped


def tag_view(tag: Tag) -> dict[str, Any]:
    """标签的对外表示；deprecated 是给界面用的显式标记。"""

    return {
        "id": str(tag.id),
        "org_id": str(tag.org_id),
        "parent_id": str(tag.parent_id) if tag.parent_id else None,
        "name": tag.name,
        "slug": tag.slug,
        "sort_order": tag.sort_order,
        "status": tag.status,
        "deprecated": tag.status == "deprecated",
        "deprecated_at": _iso(tag.deprecated_at),
        "deprecation_reason": tag.deprecation_reason,
        "replacement_id": str(tag.replacement_id) if tag.replacement_id else None,
        "created_at": _iso(tag.created_at),
        "updated_at": _iso(tag.updated_at),
    }


def reference_view(reference: TagReference) -> dict[str, Any]:
    """引用行的对外表示；绑定成功的行必然是当前 org 下的 active 标签引用。"""

    return {
        "id": str(reference.id),
        "org_id": str(reference.org_id),
        "tag_id": str(reference.tag_id),
        "object_type": reference.object_type,
        "object_id": str(reference.object_id),
        "merged_into_id": str(reference.merged_into_id) if reference.merged_into_id else None,
        "created_at": _iso(reference.created_at),
    }


def get_tag(
    session: Session,
    org_id: uuid.UUID,
    tag_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Tag:
    """按组织取未删除标签；for_update 用于停用 / 迁移的行锁。"""

    stmt = select(Tag).where(Tag.id == tag_id, Tag.org_id == org_id, Tag.deleted_at.is_(None))
    if for_update:
        stmt = stmt.with_for_update()
    tag = session.execute(stmt).scalar_one_or_none()
    if tag is None:
        raise _fail(404, "tag_not_found", "标签不存在或已删除", tag_id=str(tag_id))
    return tag


def create_tag(session: Session, ctx: RequestContext, payload: TagCreate) -> Tag:
    """新建标签；父标签必须是启用状态。"""

    if payload.parent_id is not None:
        parent = get_tag(session, ctx.org_id, payload.parent_id)
        if parent.status == "deprecated":
            raise _fail(409, "parent_deprecated", "父标签已停用，不能再新建子标签", parent_id=str(parent.id))
    tag = Tag(
        id=uuid.uuid4(),
        org_id=ctx.org_id,
        site_id=ctx.site_id,
        parent_id=payload.parent_id,
        name=payload.name,
        slug=payload.slug,
        sort_order=payload.sort_order,
        status="active",
        created_by=ctx.actor_id,
    )
    session.add(tag)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise _fail(409, "duplicate_tag_name", "同一父标签下已存在同名标签") from None
    session.refresh(tag)
    return tag


def list_tags(
    session: Session,
    org_id: uuid.UUID,
    *,
    status: str | None = None,
    parent_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    stmt = select(Tag).where(Tag.org_id == org_id, Tag.deleted_at.is_(None))
    if status is not None:
        stmt = stmt.where(Tag.status == status)
    if parent_id is not None:
        stmt = stmt.where(Tag.parent_id == parent_id)
    stmt = stmt.order_by(Tag.sort_order, Tag.name)
    items = [tag_view(tag) for tag in session.execute(stmt).scalars().all()]
    return {"items": items, "count": len(items)}


def _children(
    session: Session,
    org_id: uuid.UUID,
    tag_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> list[Tag]:
    """取直接子标签。for_update=True 时对子行加 FOR UPDATE，供停用的 409 判定使用。"""

    stmt = (
        select(Tag)
        .where(Tag.org_id == org_id, Tag.parent_id == tag_id, Tag.deleted_at.is_(None))
        .order_by(Tag.sort_order, Tag.name)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return list(session.execute(stmt).scalars().all())


def reference_summary(session: Session, org_id: uuid.UUID, tag_id: uuid.UUID) -> dict[str, Any]:
    """引用总数与按对象类型分组的明细（不含样例行）。"""

    where = (
        TagReference.org_id == org_id,
        TagReference.tag_id == tag_id,
        TagReference.deleted_at.is_(None),
        TagReference.merged_into_id.is_(None),
    )
    total = session.scalar(select(func.count()).select_from(TagReference).where(*where)) or 0
    rows = session.execute(
        select(TagReference.object_type, func.count().label("count"))
        .where(*where)
        .group_by(TagReference.object_type)
        .order_by(func.count().desc(), TagReference.object_type)
    ).all()
    return {
        "total": int(total),
        "by_object_type": [{"object_type": row[0], "count": int(row[1])} for row in rows],
    }


def reference_stats(
    session: Session,
    org_id: uuid.UUID,
    tag_id: uuid.UUID,
    limit: int = MAX_REFERENCES_IN_STATS,
) -> dict[str, Any]:
    """停用前的引用统计接口：总数、分组、样例行、子标签与阻断项。"""

    tag = get_tag(session, org_id, tag_id)
    summary = reference_summary(session, org_id, tag_id)
    children = _children(session, org_id, tag_id)
    active_children = [child for child in children if child.status == "active"]
    where = (
        TagReference.org_id == org_id,
        TagReference.tag_id == tag_id,
        TagReference.deleted_at.is_(None),
        TagReference.merged_into_id.is_(None),
    )
    sample = session.execute(
        select(TagReference, TaggedObject.title)
        .outerjoin(
            TaggedObject,
            (TaggedObject.id == TagReference.object_id)
            & (TaggedObject.object_type == TagReference.object_type),
        )
        .where(*where)
        .order_by(TagReference.created_at.desc(), TagReference.id)
        .limit(limit)
    ).all()
    deprecated = tag.status == "deprecated"
    references = [
        {
            "reference_id": str(reference.id),
            "object_type": reference.object_type,
            "object_id": str(reference.object_id),
            "object_title": title,
            "merged_into_id": str(reference.merged_into_id) if reference.merged_into_id else None,
            "deprecated": deprecated,
            "tag_status": tag.status,
            "created_at": _iso(reference.created_at),
        }
        for reference, title in sample
    ]
    blockers: list[dict[str, Any]] = []
    if active_children:
        blockers.append(
            {
                "code": "has_active_children",
                "message": "存在未停用的子标签，需先处理子标签",
                "count": len(active_children),
                "children": [str(child.id) for child in active_children],
            }
        )
    if deprecated:
        blockers.append({"code": "tag_already_deprecated", "message": "标签已停用"})
    return {
        "tag": tag_view(tag),
        "deprecated": deprecated,
        "total": summary["total"],
        "by_object_type": summary["by_object_type"],
        "children_total": len(children),
        "active_children": len(active_children),
        "children": [tag_view(child) for child in children],
        "blockers": blockers,
        "can_deprecate": tag.status == "active" and not active_children,
        "items": references,
        "truncated": summary["total"] > len(references),
        "generated_at": _iso(_now()),
    }


def _chunks(ids: list[uuid.UUID], size: int = BATCH_SIZE) -> Iterator[list[uuid.UUID]]:
    """按固定大小切分 id 列表，供批量 UPDATE 使用。"""

    for start in range(0, len(ids), size):
        yield ids[start : start + size]


def _move_references(
    session: Session,
    org_id: uuid.UUID,
    source_tag_id: uuid.UUID,
    replacement_tag_id: uuid.UUID,
) -> dict[str, int]:
    """把源标签的 active 引用迁到替代标签；重复自然键保留源行并写合并指针。

    判重只按自然键 ``(object_type, object_id)``：merge 表示替代标签已有同一对象，
    源行保留（``deleted_at`` 仍为 NULL）并写 ``merged_into_id = 目标引用 id``；move
    表示替代标签没有该对象，源行改挂 ``tag_id``。批量 UPDATE 不触发 ORM 同步，
    函数结束后由调用方 commit 并 refresh 标签。
    """

    source_rows = session.execute(
        select(TagReference.id, TagReference.object_type, TagReference.object_id).where(
            TagReference.org_id == org_id,
            TagReference.tag_id == source_tag_id,
            TagReference.deleted_at.is_(None),
            TagReference.merged_into_id.is_(None),
        )
    ).all()
    if not source_rows:
        return {"moved": 0, "merged": 0}
    # 自然键 -> 目标标签上的 active 引用 id；id 只用于 UPDATE 定位，不参与判重。
    replacement_keys = {
        (object_type, object_id): reference_id
        for reference_id, object_type, object_id in session.execute(
            select(TagReference.id, TagReference.object_type, TagReference.object_id).where(
                TagReference.org_id == org_id,
                TagReference.tag_id == replacement_tag_id,
                TagReference.deleted_at.is_(None),
                TagReference.merged_into_id.is_(None),
            )
        ).all()
    }
    move_ids: list[uuid.UUID] = []
    merge_targets: dict[uuid.UUID, list[uuid.UUID]] = {}
    for reference_id, object_type, object_id in source_rows:
        target_id = replacement_keys.get((object_type, object_id))
        if target_id is None:
            move_ids.append(reference_id)
        else:
            merge_targets.setdefault(target_id, []).append(reference_id)
    now = _now()
    merged = 0
    for target_id, merge_ids in merge_targets.items():
        merged += len(merge_ids)
        for chunk in _chunks(merge_ids):
            session.execute(
                update(TagReference)
                .where(TagReference.id.in_(chunk))
                .values(merged_into_id=target_id, updated_at=now)
                .execution_options(synchronize_session=False)
            )
    for chunk in _chunks(move_ids):
        session.execute(
            update(TagReference)
            .where(TagReference.id.in_(chunk))
            .values(tag_id=replacement_tag_id, updated_at=now)
            .execution_options(synchronize_session=False)
        )
    return {"moved": len(move_ids), "merged": merged}


@_lock_timeout_guard
def deprecate_tag(
    session: Session,
    ctx: RequestContext,
    tag_id: uuid.UUID,
    payload: DeprecateRequest,
) -> dict[str, Any]:
    """停用标签：先查子标签阻断项，再落停用标记；引用行一律保持原样。

    ``replacement_id`` 只作为“建议替代标签”记录，不在这里迁移引用。迁移必须由
    调用方显式请求 ``POST /tags/{id}/migrate-references``；停用响应返回
    ``references_retained`` 与 ``migration.endpoint`` 供前端引导。

    并发正确性：本函数在单个事务里先对标签行与直接子标签行都取 FOR UPDATE。外键
    ``parent_id -> taxonomy_tags.id`` 的插入检查会对父行取 FOR KEY SHARE，与父行的
    FOR UPDATE 冲突，因此并发插入子标签会被阻塞到本事务结束；「读子标签 -> 判 409 ->
    写停用标记」因此是原子的，不会出现刚判定无子标签、提交前又冒出 active 子标签。

    可用性：锁等待上限 3s，超时快速失败（503 ``tag_locked``），避免长事务无限阻塞
    同标签的并发读写；其他 ``OperationalError`` 仍按 500 抛出。
    """

    tag = get_tag(session, ctx.org_id, tag_id, for_update=True)
    children = _children(session, ctx.org_id, tag_id, for_update=True)
    active_children = [child for child in children if child.status == "active"]
    code = evaluate_deprecation(
        tag_status=tag.status,
        has_active_children=bool(active_children),
        replacement_id=payload.replacement_id,
        tag_id=tag.id,
    )
    if code == "tag_already_deprecated":
        raise _fail(
            ERROR_STATUS[code],
            code,
            MESSAGES[code],
            deprecated_at=_iso(tag.deprecated_at),
        )
    if code == "has_active_children":
        raise _fail(
            ERROR_STATUS[code],
            code,
            MESSAGES[code],
            children=[tag_view(child) for child in active_children],
        )
    if code is not None:
        raise _fail(ERROR_STATUS[code], code, MESSAGES[code])

    replacement: Tag | None = None
    if payload.replacement_id is not None:
        replacement = get_tag(session, ctx.org_id, payload.replacement_id)
        replacement_code = evaluate_replacement(replacement_status=replacement.status)
        if replacement_code is not None:
            raise _fail(
                ERROR_STATUS[replacement_code],
                replacement_code,
                MESSAGES[replacement_code],
                replacement=tag_view(replacement),
            )

    summary_before = reference_summary(session, ctx.org_id, tag.id)
    now = _now()
    tag.status = "deprecated"
    tag.deprecated_at = now
    tag.deprecated_by = ctx.actor_id
    tag.deprecation_reason = payload.reason
    tag.replacement_id = payload.replacement_id
    tag.updated_at = now
    session.commit()
    session.refresh(tag)
    return {
        "tag": tag_view(tag),
        "children": [
            {"id": str(child.id), "name": child.name, "status": child.status}
            for child in children
        ],
        "references_retained": summary_before["total"],
        "replacement_id": str(tag.replacement_id) if tag.replacement_id else None,
        "migration": {
            "required": True,
            "endpoint": f"/api/taxonomy/tags/{tag.id}/migrate-references",
        },
    }


@_lock_timeout_guard
def migrate_references(
    session: Session,
    ctx: RequestContext,
    tag_id: uuid.UUID,
    replacement_id: uuid.UUID | None,
) -> dict[str, Any]:
    """已停用标签的一键引用迁移；锁等待上限 3s，超时返回 503 ``tag_locked``。

    迁移是独立接口：标签必须已停用、没有 active 子标签、替代标签自身处于
    active。自然键 ``(object_type, object_id)`` 判重后，重复行保留并写
    ``merged_into_id``、唯一行改挂；所有 UPDATE 与标签 ``replacement_id`` 更新
    在同一事务提交。
    """

    tag = get_tag(session, ctx.org_id, tag_id, for_update=True)
    if tag.status != "deprecated":
        raise _fail(409, "tag_not_deprecated", "只有已停用的标签才能迁移引用")
    children = _children(session, ctx.org_id, tag_id, for_update=True)
    active_children = [child for child in children if child.status == "active"]
    if active_children:
        raise _fail(
            409,
            "has_active_children",
            MESSAGES["has_active_children"],
            children=[tag_view(child) for child in active_children],
        )
    if replacement_id is None:
        raise _fail(400, "replacement_required", MESSAGES["replacement_required"])
    if replacement_id == tag.id:
        raise _fail(422, "replacement_is_self", "替代标签不能是标签自身")
    replacement = get_tag(session, ctx.org_id, replacement_id)
    if replacement.status != "active":
        raise _fail(
            422,
            "replacement_not_active",
            "替代标签必须处于启用状态",
            replacement=tag_view(replacement),
        )
    result = _move_references(session, ctx.org_id, tag.id, replacement.id)
    tag.replacement_id = replacement.id
    tag.updated_at = _now()
    session.commit()
    session.refresh(tag)
    return {
        "tag": tag_view(tag),
        "replacement": tag_view(replacement),
        "migration": {
            "moved": result["moved"],
            "merged": result["merged"],
            "migrated_references": result["moved"] + result["merged"],
        },
    }


def object_view(session: Session, obj: TaggedObject) -> dict[str, Any]:
    """对象详情：标签带 deprecated 标记，引用行保持原样。"""

    rows = session.execute(
        select(TagReference, Tag)
        .join(Tag, Tag.id == TagReference.tag_id)
        .where(
            TagReference.org_id == obj.org_id,
            TagReference.object_type == obj.object_type,
            TagReference.object_id == obj.id,
            TagReference.deleted_at.is_(None),
            TagReference.merged_into_id.is_(None),
        )
        .order_by(Tag.name)
    ).all()
    tags: list[dict[str, Any]] = []
    for reference, tag in rows:
        view = tag_view(tag)
        view["reference_id"] = str(reference.id)
        tags.append(view)
    deprecated_count = len([item for item in tags if item["deprecated"]])
    return {
        "id": str(obj.id),
        "org_id": str(obj.org_id),
        "site_id": str(obj.site_id) if obj.site_id else None,
        "object_type": obj.object_type,
        "title": obj.title,
        "created_at": _iso(obj.created_at),
        "updated_at": _iso(obj.updated_at),
        "tags": tags,
        "tag_count": len(tags),
        "deprecated_tag_count": deprecated_count,
    }


def assert_tags_selectable(
    session: Session,
    ctx: RequestContext,
    tag_ids: list[uuid.UUID],
) -> list[Tag]:
    """AC1 共用护栏：锁定并校验标签全部存在且处于 active；否则 422。"""

    unique_ids = list(dict.fromkeys(tag_ids))
    if not unique_ids:
        return []
    tags = list(
        session.execute(
            select(Tag)
            .where(
                Tag.id.in_(unique_ids),
                Tag.org_id == ctx.org_id,
                Tag.deleted_at.is_(None),
            )
            .order_by(Tag.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )
    found = {tag.id for tag in tags}
    missing = [str(tag_id) for tag_id in unique_ids if tag_id not in found]
    if missing:
        raise _fail(422, "unknown_tag", "标签不存在或不属于当前组织", tag_ids=missing)
    deprecated = [tag for tag in tags if tag.status != "active"]
    if deprecated:
        raise _fail(
            422,
            "tag_deprecated",
            "已停用标签不能被选用",
            tags=[tag_view(tag) for tag in deprecated],
        )
    return tags


def create_tag_reference(
    session: Session,
    ctx: RequestContext,
    tag_id: uuid.UUID,
    payload: ReferenceCreate,
) -> dict[str, Any]:
    """给标签绑定对象引用；这是 AC1 在本单标签域的主路径证据。"""

    if payload.object_type not in ALLOWED_OBJECT_TYPES:
        raise _fail(
            ERROR_STATUS["invalid_object_type"],
            "invalid_object_type",
            MESSAGES["invalid_object_type"],
            object_type=payload.object_type,
            allowed=sorted(ALLOWED_OBJECT_TYPES),
        )
    tag = assert_tags_selectable(session, ctx, [tag_id])[0]
    existing = session.execute(
        select(TagReference.id)
        .where(
            TagReference.org_id == ctx.org_id,
            TagReference.tag_id == tag.id,
            TagReference.object_type == payload.object_type,
            TagReference.object_id == payload.object_id,
            TagReference.deleted_at.is_(None),
            TagReference.merged_into_id.is_(None),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if existing is not None:
        raise _fail(
            ERROR_STATUS["reference_exists"], "reference_exists", MESSAGES["reference_exists"]
        )
    reference = TagReference(
        id=uuid.uuid4(),
        org_id=ctx.org_id,
        site_id=ctx.site_id,
        tag_id=tag.id,
        object_type=payload.object_type,
        object_id=payload.object_id,
        created_by=ctx.actor_id,
    )
    session.add(reference)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise _fail(
            ERROR_STATUS["reference_exists"],
            "reference_exists",
            MESSAGES["reference_exists"],
        ) from None
    session.refresh(reference)
    return reference_view(reference)


def create_tagged_object(
    session: Session,
    ctx: RequestContext,
    payload: ObjectCreate,
) -> dict[str, Any]:
    """新建对象并绑定标签；任一标签已停用则整体拒绝。"""

    tags = assert_tags_selectable(session, ctx, payload.tag_ids)
    obj = TaggedObject(
        id=uuid.uuid4(),
        org_id=ctx.org_id,
        site_id=ctx.site_id,
        object_type=payload.object_type,
        title=payload.title,
        created_by=ctx.actor_id,
    )
    session.add(obj)
    session.flush()
    for tag in tags:
        session.add(
            TagReference(
                id=uuid.uuid4(),
                org_id=ctx.org_id,
                site_id=ctx.site_id,
                tag_id=tag.id,
                object_type=payload.object_type,
                object_id=obj.id,
                created_by=ctx.actor_id,
            )
        )
    session.commit()
    session.refresh(obj)
    return object_view(session, obj)


def get_tagged_object(session: Session, org_id: uuid.UUID, object_id: uuid.UUID) -> dict[str, Any]:
    obj = session.execute(
        select(TaggedObject).where(
            TaggedObject.id == object_id,
            TaggedObject.org_id == org_id,
            TaggedObject.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if obj is None:
        raise _fail(404, "object_not_found", "对象不存在或已删除", object_id=str(object_id))
    return object_view(session, obj)


def list_objects(
    session: Session,
    org_id: uuid.UUID,
    *,
    object_type: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    stmt = select(TaggedObject).where(TaggedObject.org_id == org_id, TaggedObject.deleted_at.is_(None))
    if object_type is not None:
        stmt = stmt.where(TaggedObject.object_type == object_type)
    stmt = stmt.order_by(TaggedObject.created_at.desc()).limit(limit)
    items = [object_view(session, obj) for obj in session.execute(stmt).scalars().all()]
    return {"items": items, "count": len(items)}

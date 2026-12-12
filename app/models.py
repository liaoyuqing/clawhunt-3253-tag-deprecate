"""SQLAlchemy 2.0 ORM 模型：标签、引用、被标记对象。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, Uuid, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """所有标签中心表的声明基类。"""


class TimestampMixin:
    """统一审计字段（软删除按 deleted_at 判定）。"""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Tag(TimestampMixin, Base):
    """标签树节点；status 只有 active / deprecated 两态。"""

    __tablename__ = "taxonomy_tags"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'deprecated')", name="ck_taxonomy_tags_status"),
        CheckConstraint(
            "(status = 'active' AND deprecated_at IS NULL) OR "
            "(status = 'deprecated' AND deprecated_at IS NOT NULL)",
            name="ck_taxonomy_tags_deprecation_state",
        ),
        CheckConstraint(
            "replacement_id IS NULL OR replacement_id <> id",
            name="ck_taxonomy_tags_replacement_not_self",
        ),
        Index(
            "uq_taxonomy_tags_org_parent_name",
            "org_id",
            "parent_id",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_taxonomy_tags_org_status", "org_id", "status", "deleted_at"),
        Index("ix_taxonomy_tags_org_parent", "org_id", "parent_id"),
        Index("ix_taxonomy_tags_org_replacement", "org_id", "replacement_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("taxonomy_tags.id", ondelete="RESTRICT")
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str | None] = mapped_column(String(80))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'active'"))
    deprecated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deprecated_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    deprecation_reason: Mapped[str | None] = mapped_column(Text)
    replacement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("taxonomy_tags.id", ondelete="SET NULL")
    )


class TaggedObject(TimestampMixin, Base):
    """最小的被标记对象表，用于演示新建对象选标签的完整链路。"""

    __tablename__ = "taxonomy_objects"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    object_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)


class TagReference(TimestampMixin, Base):
    """标签被对象引用的多态关联表；停用不影响既有行。"""

    __tablename__ = "taxonomy_tag_references"
    __table_args__ = (
        Index(
            "uq_tag_references_active",
            "tag_id",
            "object_type",
            "object_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND merged_into_id IS NULL"),
        ),
        Index("ix_tag_references_org_tag", "org_id", "tag_id", "deleted_at"),
        Index(
            "ix_tag_references_org_object",
            "org_id",
            "object_type",
            "object_id",
            "deleted_at",
        ),
        Index("ix_tag_references_merged_into", "merged_into_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    tag_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("taxonomy_tags.id", ondelete="RESTRICT"), nullable=False
    )
    object_type: Mapped[str] = mapped_column(String(64), nullable=False)
    object_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    # 合并保留源行：指向目标标签上同一自然键的 active 引用；非空即视为已并入、不再 active。
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("taxonomy_tag_references.id", ondelete="SET NULL")
    )

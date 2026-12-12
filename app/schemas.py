"""请求体模型与入口校验。"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field, field_validator


class TagCreate(BaseModel):
    """新建标签。"""

    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=80)
    parent_id: uuid.UUID | None = None
    sort_order: int = Field(default=0, ge=0, le=10000)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name 不能为空")
        return cleaned


class DeprecateRequest(BaseModel):
    """停用标签；默认只停用、不迁移引用，migrate_references=true 才同请求迁移。"""

    reason: str = Field(min_length=1, max_length=500)
    replacement_id: uuid.UUID | None = None
    migrate_references: bool = Field(
        default=False,
        description="为 true 时在同一事务内把引用迁移到 replacement_id；缺 replacement_id 返回 400。",
    )

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("reason 不能为空")
        return cleaned


class MigrateReferencesRequest(BaseModel):
    """一键迁移引用。"""

    replacement_id: uuid.UUID | None = Field(
        default=None,
        description="替代标签 id；缺失时服务端返回 400 replacement_required。",
    )


class ReferenceCreate(BaseModel):
    """在本单范围内给标签绑定一条对象引用。"""

    object_type: str = Field(min_length=1, max_length=64)
    object_id: uuid.UUID

    @field_validator("object_type")
    @classmethod
    def _clean_object_type(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("object_type 不能为空")
        return cleaned


class ObjectCreate(BaseModel):
    """新建对象并选用标签；标签必须全部是启用状态。"""

    object_type: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    tag_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)

    @field_validator("object_type")
    @classmethod
    def _clean_object_type(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("object_type 不能为空")
        return cleaned

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("title 不能为空")
        return cleaned

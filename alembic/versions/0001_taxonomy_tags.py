"""Taxonomy tables: tags, tagged objects and tag references."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "taxonomy_tags",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=True),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'active'"), nullable=False),
        sa.Column("deprecated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deprecated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("deprecation_reason", sa.Text(), nullable=True),
        sa.Column("replacement_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["parent_id"], ["taxonomy_tags.id"], name="fk_taxonomy_tags_parent", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["replacement_id"], ["taxonomy_tags.id"], name="fk_taxonomy_tags_replacement", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_taxonomy_tags"),
        sa.CheckConstraint("status IN ('active', 'deprecated')", name="ck_taxonomy_tags_status"),
        sa.CheckConstraint(
            "(status = 'active' AND deprecated_at IS NULL) OR (status = 'deprecated' AND deprecated_at IS NOT NULL)",
            name="ck_taxonomy_tags_deprecation_state",
        ),
        sa.CheckConstraint("replacement_id IS NULL OR replacement_id <> id", name="ck_taxonomy_tags_replacement_not_self"),
    )
    op.create_index("ix_taxonomy_tags_org_status", "taxonomy_tags", ["org_id", "status", "deleted_at"])
    op.create_index("ix_taxonomy_tags_org_parent", "taxonomy_tags", ["org_id", "parent_id"])
    op.create_index("ix_taxonomy_tags_org_replacement", "taxonomy_tags", ["org_id", "replacement_id"])
    op.execute(
        "CREATE UNIQUE INDEX uq_taxonomy_tags_org_parent_name "
        "ON taxonomy_tags (org_id, parent_id, name) NULLS NOT DISTINCT "
        "WHERE deleted_at IS NULL"
    )

    op.create_table(
        "taxonomy_objects",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("object_type", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_taxonomy_objects"),
    )
    op.create_index(
        "ix_taxonomy_objects_org_type",
        "taxonomy_objects",
        ["org_id", "object_type", "created_at"],
    )

    op.create_table(
        "taxonomy_tag_references",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("tag_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("object_type", sa.String(length=64), nullable=False),
        sa.Column("object_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("merged_into_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["tag_id"], ["taxonomy_tags.id"], name="fk_tag_references_tag", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["merged_into_id"],
            ["taxonomy_tag_references.id"],
            name="fk_tag_references_merged_into",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_taxonomy_tag_references"),
    )
    op.create_index(
        "ix_tag_references_org_tag",
        "taxonomy_tag_references",
        ["org_id", "tag_id", "deleted_at"],
    )
    op.create_index(
        "ix_tag_references_org_object",
        "taxonomy_tag_references",
        ["org_id", "object_type", "object_id", "deleted_at"],
    )
    op.create_index("ix_tag_references_merged_into", "taxonomy_tag_references", ["merged_into_id"])
    op.execute(
        "CREATE UNIQUE INDEX uq_tag_references_active "
        "ON taxonomy_tag_references (tag_id, object_type, object_id) "
        "WHERE deleted_at IS NULL AND merged_into_id IS NULL"
    )


def downgrade() -> None:
    op.drop_table("taxonomy_tag_references")
    op.drop_table("taxonomy_objects")
    op.drop_table("taxonomy_tags")

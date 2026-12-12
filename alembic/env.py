"""Alembic 环境：在目标 schema 内执行迁移（真实 PostgreSQL 16）。"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, text

from app.config import load_settings
from app.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = load_settings()
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """离线模式仅生成 SQL，不连接数据库。"""

    context.configure(
        url=settings.url,
        target_metadata=target_metadata,
        literal_binds=True,
        version_table_schema=settings.schema,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：建 schema、固定 search_path，再跑迁移。"""

    engine = create_engine(settings.url, pool_pre_ping=True)
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{settings.schema}"'))
        connection.execute(text(f'SET LOCAL search_path TO "{settings.schema}"'))
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

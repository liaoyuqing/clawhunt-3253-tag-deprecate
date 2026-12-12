"""数据库引擎与会话工厂；schema 通过连接的 search_path 固定。"""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import load_settings

settings = load_settings()

engine = create_engine(
    settings.url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    connect_args={"options": f"-c search_path={settings.schema}"},
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session():
    """FastAPI 依赖：提供会话并保证关闭（异常时随关闭回滚）。"""

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()

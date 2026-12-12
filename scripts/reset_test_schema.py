"""重建测试 schema：只用于生成干净的迁移证据，需显式设置 TAXONOMY_ALLOW_RESET=1。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text  # noqa: E402

from app.config import load_settings  # noqa: E402


def main() -> int:
    if os.environ.get("TAXONOMY_ALLOW_RESET") != "1":
        print("REFUSED: set TAXONOMY_ALLOW_RESET=1 to rebuild the test schema")
        return 2
    settings = load_settings()
    engine = create_engine(settings.url)
    with engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{settings.schema}" CASCADE'))
        connection.execute(text(f'CREATE SCHEMA "{settings.schema}"'))
    engine.dispose()
    print("schema", settings.schema, "recreated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

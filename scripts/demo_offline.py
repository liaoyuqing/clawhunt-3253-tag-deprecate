#!/usr/bin/env python
"""确定性离线演示：SQLite + TestClient 走完停用与显式迁移的 8 个关键步骤。

每一步都用 assert 校验期望的 200/400/409；400/409 是**被捕获后断言**的响应，
不是未捕获异常。任何断言失败都会让脚本以非 0 退出。
"""

from __future__ import annotations

import sys
import uuid
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# TestClient 的 httpx 迁移提示会打印 site-packages 绝对路径，证据里不需要。
warnings.simplefilter("ignore")

from sqlalchemy import select  # noqa: E402

from app.models import TagReference  # noqa: E402
from tests.offline_support import (  # noqa: E402
    active_ref_count,
    active_refs,
    offline_client,
)
from tests.support import (  # noqa: E402
    ORG_A,
    create_object,
    create_tag,
    deprecate,
    headers,
    migrate,
    ok,
)


def _step(number: int, detail: str) -> None:
    print(f"STEP{number} OK {detail}", flush=True)


def main() -> int:
    with offline_client() as (client, session_factory):
        parent = create_tag(client, "演示父标签")
        child = create_tag(client, "演示子标签", parent_id=parent["id"])
        target = create_tag(client, "演示目标标签")
        first = ok(create_object(client, "演示对象甲", [child["id"]]), 201)
        second = ok(create_object(client, "演示对象乙", [child["id"]]), 201)
        _step(1, "tags=3 objects=2")

        retired = deprecate(client, child["id"], reason="演示停用")
        assert retired.status_code == 200, retired.text
        assert retired.json()["references_retained"] == 2
        assert active_ref_count(session_factory, tag_id=child["id"]) == 2
        _step(2, "references_retained=2")

        blocker = create_tag(client, "演示阻断子标签", parent_id=parent["id"])
        blocked = deprecate(client, parent["id"])
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["detail"]["code"] == "has_active_children"
        assert deprecate(client, blocker["id"]).status_code == 200
        _step(3, "status=409 code=has_active_children")

        parent_retired = deprecate(client, parent["id"])
        assert parent_retired.status_code == 200, parent_retired.text
        assert parent_retired.json()["tag"]["status"] == "deprecated"
        _step(4, "status=200 parent=deprecated")

        active_migrate = migrate(client, target["id"], str(uuid.uuid4()))
        assert active_migrate.status_code == 409, active_migrate.text
        assert active_migrate.json()["detail"]["code"] == "tag_not_deprecated"
        _step(5, "status=409 code=tag_not_deprecated")

        missing = client.post(
            f"/api/taxonomy/tags/{child['id']}/migrate-references",
            json={},
            headers=headers(),
        )
        assert missing.status_code == 400, missing.text
        assert missing.json()["detail"]["code"] == "replacement_required"
        _step(6, "status=400 code=replacement_required")

        moved = migrate(client, child["id"], target["id"])
        assert moved.status_code == 200, moved.text
        assert moved.json()["migration"]["moved"] == 2
        assert active_ref_count(session_factory, tag_id=child["id"]) == 0
        assert active_ref_count(session_factory, tag_id=target["id"]) == 2
        _step(7, "moved=2 references_on_target=2")

        with session_factory() as session:
            session.add(
                TagReference(
                    org_id=ORG_A,
                    tag_id=uuid.UUID(child["id"]),
                    object_type="member_company",
                    object_id=uuid.UUID(first["id"]),
                )
            )
            session.commit()
        merged = migrate(client, child["id"], target["id"])
        assert merged.status_code == 200, merged.text
        assert merged.json()["migration"]["merged"] == 1
        assert active_ref_count(session_factory, tag_id=child["id"]) == 1
        assert active_ref_count(session_factory, tag_id=target["id"]) == 2
        assert len(active_refs(session_factory, tag_id=target["id"])) == 2
        with session_factory() as session:
            source_row = session.scalars(
                select(TagReference).where(TagReference.tag_id == uuid.UUID(child["id"]))
            ).one()
            target_row = session.scalars(
                select(TagReference).where(
                    TagReference.tag_id == uuid.UUID(target["id"]),
                    TagReference.object_id == uuid.UUID(first["id"]),
                )
            ).one()
        assert source_row.deleted_at is None
        assert source_row.tag_id == uuid.UUID(child["id"])
        assert target_row.tag_id == uuid.UUID(target["id"])
        assert len(active_refs(session_factory, tag_id=child["id"])) == 1
        _step(8, "merged=1 source_kept=1 references_on_target=2")

    print("DEMO_ALL_OK", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

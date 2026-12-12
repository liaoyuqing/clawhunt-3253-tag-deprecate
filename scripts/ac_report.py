"""逐条 AC 的可读证据：跑真实接口，输出固定字段的检查表。"""

from __future__ import annotations

import os
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
os.environ.setdefault("APP_ENV", "test")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db import engine  # noqa: E402
from app.main import app  # noqa: E402
from tests.support import ACTOR, ORG_A, SITE_A  # noqa: E402

HEADERS = {
    "X-Org-Id": str(ORG_A),
    "X-Site-Id": str(SITE_A),
    "X-Actor-Id": str(ACTOR),
}

ROWS: list[tuple[str, str, str, str, bool, str]] = []


def record(ac: str, item: str, expected: str, actual: str, passed: bool, evidence: str) -> None:
    ROWS.append((ac, item, expected, actual, passed, evidence))


def truncate() -> None:
    with engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE taxonomy_tag_references, taxonomy_objects, taxonomy_tags CASCADE")
        )


def create_tag(client: TestClient, name: str, parent_id: str | None = None) -> dict:
    payload: dict[str, str] = {"name": name}
    if parent_id is not None:
        payload["parent_id"] = parent_id
    response = client.post("/api/taxonomy/tags", json=payload, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()["tag"]


def deprecate(client: TestClient, tag_id: str) -> object:
    return client.post(
        f"/api/taxonomy/tags/{tag_id}/deprecate",
        json={"reason": "证据脚本停用"},
        headers=HEADERS,
    )


def create_object(client: TestClient, title: str, tag_ids: list[str]) -> object:
    return client.post(
        "/api/taxonomy/objects",
        json={"object_type": "member_company", "title": title, "tag_ids": tag_ids},
        headers=HEADERS,
    )


def scenario_ac1(client: TestClient) -> None:
    tag = create_tag(client, "证据-AC1-标签")
    deprecate(client, tag["id"])
    response = create_object(client, "证据-AC1-新对象", [tag["id"]])
    code = response.json().get("detail", {}).get("code") if response.headers.get("content-type", "").startswith("application/json") else None
    passed = response.status_code == 422 and code == "tag_deprecated"
    record("AC1", "new_object_with_deprecated_tag", "HTTP 422 code=tag_deprecated", f"HTTP {response.status_code} code={code}", passed, "tests/test_ac1_selection_guard.py::test_deprecated_tag_is_rejected_for_new_object")
    with engine.connect() as connection:
        objects = connection.execute(text("SELECT count(*) FROM taxonomy_objects")).scalar_one()
    record("AC1", "rejected_selection_persists_nothing", "objects=0", f"objects={objects}", objects == 0, "tests/test_ac1_selection_guard.py::test_rejected_selection_persists_nothing")


def scenario_ac2(client: TestClient) -> None:
    tag = create_tag(client, "证据-AC2-标签")
    created = create_object(client, "证据-AC2-对象", [tag["id"]])
    assert created.status_code == 201, created.text
    object_id = created.json()["id"]
    deprecate(client, tag["id"])
    detail = client.get(f"/api/taxonomy/objects/{object_id}", headers=HEADERS).json()
    rows = detail["tag_count"]
    flagged = detail["tags"][0]["deprecated"] if rows else False
    record("AC2", "reference_rows_after_deprecation", "tag_count=1", f"tag_count={rows}", rows == 1, "tests/test_ac2_references_preserved.py::test_existing_references_survive_deprecation")
    record("AC2", "object_detail_deprecated_flag", "deprecated=true", f"deprecated={str(flagged).lower()}", flagged is True, "tests/test_ac2_references_preserved.py::test_existing_references_survive_deprecation")
    stats = client.get(f"/api/taxonomy/tags/{tag['id']}/references", headers=HEADERS).json()
    record("AC2", "reference_stats_deprecated_flag", "deprecated=true can_deprecate=false", f"deprecated={str(stats['deprecated']).lower()} can_deprecate={str(stats['can_deprecate']).lower()}", stats["deprecated"] is True and stats["can_deprecate"] is False, "tests/test_ac2_references_preserved.py::test_reference_endpoint_marks_deprecated_after_deprecation")


def scenario_ac3(client: TestClient) -> None:
    parent = create_tag(client, "证据-AC3-父标签")
    create_tag(client, "证据-AC3-子标签", parent_id=parent["id"])
    response = deprecate(client, parent["id"])
    code = response.json().get("detail", {}).get("code")
    children = response.json().get("detail", {}).get("children", [])
    passed = response.status_code == 409 and code == "has_active_children" and len(children) == 1
    record("AC3", "parent_with_active_child", "HTTP 409 code=has_active_children children=1", f"HTTP {response.status_code} code={code} children={len(children)}", passed, "tests/test_ac3_children_guard.py::test_parent_with_active_child_returns_409")
    status = client.get(f"/api/taxonomy/tags/{parent['id']}", headers=HEADERS).json()["tag"]["status"]
    record("AC3", "parent_status_after_conflict", "status=active", f"status={status}", status == "active", "tests/test_ac3_children_guard.py::test_parent_stays_active_after_409")


def render() -> str:
    widths = [4, 32, 42, 42, 8, 0]
    header = "AC | ITEM | EXPECTED | ACTUAL | RESULT | EVIDENCE"
    lines = [header, "|" + "|".join("-" * width for width in widths[:5]) + "|"]
    for ac, item, expected, actual, passed, evidence in ROWS:
        result = "PASS" if passed else "FAIL"
        lines.append(f"{ac} | {item} | {expected} | {actual} | {result} | {evidence}")
    total = len(ROWS)
    passed_total = len([row for row in ROWS if row[4]])
    lines.append("")
    lines.append(f"SUMMARY: {passed_total}/{total} checks passed")
    return "\n".join(lines)


def main() -> int:
    truncate()
    with TestClient(app) as client:
        scenario_ac1(client)
        scenario_ac2(client)
        scenario_ac3(client)
    report = render()
    print(report)
    target = ROOT / "docs" / "checks" / "ac-states.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report + "\n", encoding="utf-8")
    failed = [row for row in ROWS if not row[4]]
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())

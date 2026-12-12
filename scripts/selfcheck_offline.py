"""离线自检：不连接数据库、不装额外依赖，断言模型元数据、停用状态机与错误码映射。"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import CheckConstraint, Index
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.models import Base, Tag, TagReference
from app.service import ERROR_STATUS, evaluate_deprecation, evaluate_replacement

EXPECTED_TABLES = {"taxonomy_tags", "taxonomy_objects", "taxonomy_tag_references"}
ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
TAG = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OTHER = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")

CHECKS: list[tuple[str, Callable[[], None]]] = []


def check(name: str):
    """注册一条检查项。"""

    def register(fn: Callable[[], None]) -> Callable[[], None]:
        CHECKS.append((name, fn))
        return fn

    return register


def _norm(value: Any) -> str:
    """把 SQL 表达式压成可比对的形式（忽略括号与空白差异）。"""

    text = str(value).lower().replace("(", " ").replace(")", " ")
    return " ".join(text.split())


def _check_constraints(table) -> dict[str, CheckConstraint]:
    return {c.name: c for c in table.constraints if isinstance(c, CheckConstraint) and c.name}


def _index(table, name: str) -> Index:
    for index in table.indexes:
        if index.name == name:
            return index
    raise AssertionError(f"索引缺失: {name}")


def _index_option(index: Index, key: str) -> Any:
    options = index.dialect_options.get("postgresql") or {}
    return options.get(key) if hasattr(options, "get") else None


@check("三张表：taxonomy_tags / taxonomy_objects / taxonomy_tag_references")
def tables_exist() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES, sorted(Base.metadata.tables)


@check("CHECK ck_taxonomy_tags_status：status IN (active, deprecated)")
def check_status() -> None:
    constraint = _check_constraints(Tag.__table__)["ck_taxonomy_tags_status"]
    assert _norm(constraint.sqltext) == "status in 'active', 'deprecated'", _norm(constraint.sqltext)


@check("CHECK ck_taxonomy_tags_deprecation_state：status 与 deprecated_at 双向一致")
def check_deprecation_state() -> None:
    constraint = _check_constraints(Tag.__table__)["ck_taxonomy_tags_deprecation_state"]
    expected = (
        "status = 'active' and deprecated_at is null or "
        "status = 'deprecated' and deprecated_at is not null"
    )
    assert _norm(constraint.sqltext) == expected, _norm(constraint.sqltext)


@check("CHECK ck_taxonomy_tags_replacement_not_self：replacement_id 不能自指")
def check_replacement_not_self() -> None:
    constraint = _check_constraints(Tag.__table__)["ck_taxonomy_tags_replacement_not_self"]
    assert _norm(constraint.sqltext) == "replacement_id is null or replacement_id <> id"


@check("UNIQUE uq_taxonomy_tags_org_parent_name：NULLS NOT DISTINCT 且仅未软删行")
def check_tag_unique_index() -> None:
    index = _index(Tag.__table__, "uq_taxonomy_tags_org_parent_name")
    assert index.unique is True
    assert [column.name for column in index.columns] == ["org_id", "parent_id", "name"]
    assert _index_option(index, "nulls_not_distinct") is True
    assert _norm(_index_option(index, "where")) == "deleted_at is null"


@check("UNIQUE uq_tag_references_active：同一对象不重复打标（部分唯一）")
def check_reference_unique_index() -> None:
    index = _index(TagReference.__table__, "uq_tag_references_active")
    assert index.unique is True
    assert [column.name for column in index.columns] == ["tag_id", "object_type", "object_id"]
    assert _norm(_index_option(index, "where")) == "deleted_at is null"


@check("状态机：已停用 -> 409 tag_already_deprecated")
def branch_already_deprecated() -> None:
    code = evaluate_deprecation(
        tag_status="deprecated",
        has_active_children=False,
        replacement_id=None,
        tag_id=TAG,
        migrate_references=False,
    )
    assert code == "tag_already_deprecated"
    assert ERROR_STATUS[code] == 409


@check("状态机：有 active 子标签 -> 409 has_active_children")
def branch_active_children() -> None:
    code = evaluate_deprecation(
        tag_status="active",
        has_active_children=True,
        replacement_id=None,
        tag_id=TAG,
        migrate_references=False,
    )
    assert code == "has_active_children"
    assert ERROR_STATUS[code] == 409


@check("状态机：替代标签自指 -> 422 replacement_is_self")
def branch_self_replacement() -> None:
    code = evaluate_deprecation(
        tag_status="active",
        has_active_children=False,
        replacement_id=TAG,
        tag_id=TAG,
        migrate_references=False,
    )
    assert code == "replacement_is_self"
    assert ERROR_STATUS[code] == 422


@check("状态机：替代标签非 active -> 422 replacement_not_active")
def branch_inactive_replacement() -> None:
    code = evaluate_replacement(replacement_status="deprecated")
    assert code == "replacement_not_active"
    assert ERROR_STATUS[code] == 422
    assert evaluate_replacement(replacement_status=None) is None
    assert evaluate_replacement(replacement_status="active") is None


@check("状态机：条件齐备 -> 继续（None）")
def branch_proceed() -> None:
    code = evaluate_deprecation(
        tag_status="active",
        has_active_children=False,
        replacement_id=OTHER,
        tag_id=TAG,
        migrate_references=True,
    )
    assert code is None
    assert evaluate_replacement(replacement_status="active") is None


@check("错误码映射：校验类 400/422、冲突类 409、可用性 503 覆盖全部关键码")
def error_mapping() -> None:
    expected = {
        "org_required": 400,
        "invalid_org": 400,
        "tag_already_deprecated": 409,
        "has_active_children": 409,
        "tag_deprecated": 422,
        "replacement_is_self": 422,
        "replacement_not_active": 422,
        "replacement_required": 400,
        "tag_locked": 503,
    }
    for code, status in expected.items():
        assert ERROR_STATUS.get(code) == status, f"{code}: {ERROR_STATUS.get(code)} != {status}"


PG_DIALECT = postgresql.dialect()


def _ddl(table) -> str:
    return str(CreateTable(table).compile(dialect=PG_DIALECT))


def _index_ddl(table, name: str) -> str:
    return str(CreateIndex(_index(table, name)).compile(dialect=PG_DIALECT))


@check("DDL 1/4：标签唯一索引编译出 NULLS NOT DISTINCT")
def ddl_nulls_not_distinct() -> None:
    ddl = _index_ddl(Tag.__table__, "uq_taxonomy_tags_org_parent_name")
    assert "NULLS NOT DISTINCT" in ddl, ddl


@check("DDL 2/4：两个唯一索引都是部分索引（WHERE deleted_at IS NULL）")
def ddl_partial_indexes() -> None:
    tag_ddl = _index_ddl(Tag.__table__, "uq_taxonomy_tags_org_parent_name")
    reference_ddl = _index_ddl(TagReference.__table__, "uq_tag_references_active")
    assert "WHERE deleted_at IS NULL" in tag_ddl, tag_ddl
    assert "WHERE deleted_at IS NULL" in reference_ddl, reference_ddl


@check("DDL 3/4：建表语句包含三条 CHECK 约束名")
def ddl_check_constraints() -> None:
    ddl = _ddl(Tag.__table__)
    for name in (
        "ck_taxonomy_tags_status",
        "ck_taxonomy_tags_deprecation_state",
        "ck_taxonomy_tags_replacement_not_self",
    ):
        assert name in ddl, f"{name} 未出现在 DDL: {ddl}"


@check("DDL 4/4：建表语句包含 CHECK，索引语句包含两个唯一索引名")
def ddl_index_names() -> None:
    ddl = _ddl(Tag.__table__)
    assert "CK" not in ddl or "ck_taxonomy_tags_status" in ddl
    assert "uq_taxonomy_tags_org_parent_name" in _index_ddl(Tag.__table__, "uq_taxonomy_tags_org_parent_name")
    assert "uq_tag_references_active" in _index_ddl(TagReference.__table__, "uq_tag_references_active")


def main() -> int:
    passed = 0
    ddl_total = 0
    ddl_passed = 0
    for position, (name, fn) in enumerate(CHECKS, start=1):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - 自检需要打印失败原因
            print(f"[{position:2d}/{len(CHECKS)}] FAIL  {name}")
            print(f"          {type(exc).__name__}: {exc}")
            if name.startswith("DDL "):
                ddl_total += 1
        else:
            passed += 1
            if name.startswith("DDL "):
                ddl_total += 1
                ddl_passed += 1
            print(f"[{position:2d}/{len(CHECKS)}] PASS  {name}")
    print(f"SELFCHECK {passed}/{len(CHECKS)} " + ("PASS" if passed == len(CHECKS) else "FAIL"))
    print(f"DDL {ddl_passed}/{ddl_total} " + ("PASS" if ddl_passed == ddl_total else "FAIL"))
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    exit_code = main()
    print("    EXIT_CODE=" + str(exit_code))
    raise SystemExit(exit_code)

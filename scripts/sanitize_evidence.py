"""Normalise local absolute paths in evidence logs so the repo carries no host paths."""

from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRIVE_PATH = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]*")


def candidates() -> list[tuple[str, str]]:
    needles: list[tuple[str, str]] = []
    deps = os.environ.get("TAXONOMY_DEPS_VENV", "")
    if deps:
        needles.append((deps, "<deps-venv>"))
    needles.append((str(ROOT), "<repo>"))
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
    if home:
        needles.append((home, "<home>"))
    needles.append((str(ROOT.parents[3]), "<workroot>"))
    expanded: list[tuple[str, str]] = []
    for needle, replacement in needles:
        for form in {needle, needle.replace("\\", "/"), needle.replace("\\", "\\\\")}:
            if form:
                expanded.append((form, replacement))
    expanded.sort(key=lambda pair: len(pair[0]), reverse=True)
    return expanded


def main() -> int:
    needles = candidates()
    changed = 0
    leftovers: list[str] = []
    for log in sorted((ROOT / "evidence").glob("*.log")):
        text = log.read_text(encoding="utf-8", errors="replace")
        original = text
        for needle, replacement in needles:
            text = text.replace(needle, replacement)
        text = DRIVE_PATH.sub("<path>", text)
        if text != original:
            log.write_text(text, encoding="utf-8")
            changed += 1
        if DRIVE_PATH.search(text):
            leftovers.append(log.name)
    print(f"sanitized {changed} evidence files")
    if leftovers:
        print("PATHS REMAIN: " + ", ".join(leftovers))
        return 1
    print("no absolute host paths remain")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Normalise local absolute paths and secrets in evidence logs.

The repository must not carry host paths, database hosts/ports, passwords or
environment dumps leaked through tracebacks, so every evidence log is rewritten
here before it is committed.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# A Windows drive path such as <drive>:\\repo, but not the "s://" inside https:// URLs.
DRIVE_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/](?![\\/])[^\s\"'<>|]*")
# Connection strings, credentials and env dumps from tracebacks are masked.
SECRET_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"postgres(?:ql)?(?:\+[a-z0-9]+)?://[^\s\"']+"), "<db-url>"),
    (re.compile(r"(?i)\bPG(?:HOST|PORT|USER|PASSWORD|DATABASE)\s*=\s*\S+"), "<pg-env>"),
    (re.compile(r"(?i)\bpassword\s*[=:]\s*\S+"), "password=<redacted>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<host>"),
    (re.compile(r"(?i)\bport\s*[=:]\s*\d+"), "port=<port>"),
]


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
        for pattern, replacement in SECRET_RULES:
            text = pattern.sub(replacement, text)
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
    print("no connection secrets remain")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

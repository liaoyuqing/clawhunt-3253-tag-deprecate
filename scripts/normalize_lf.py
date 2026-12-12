"""Rewrite text files with LF endings so the repo stays byte-stable across platforms."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules"}
TEXT_SUFFIXES = {".py", ".md", ".ini", ".txt", ".log", ".cfg", ".toml", ".ps1", ".mako", ".json", ".gitignore", ".coveragerc", ".gitattributes"}


def main() -> int:
    changed = 0
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix not in TEXT_SUFFIXES and path.name not in {".gitignore", ".gitattributes", ".coveragerc"}:
            continue
        raw = path.read_bytes()
        if b"\r\n" not in raw:
            continue
        path.write_bytes(raw.replace(b"\r\n", b"\n"))
        changed += 1
    print(f"normalised {changed} files to LF")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

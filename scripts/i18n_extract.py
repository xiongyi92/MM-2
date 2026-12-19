#!/usr/bin/env python3
"""Extract user-visible Chinese strings from the CloudOps frontend and backend.

The output is used to build the zh -> en dictionary consumed by the runtime i18n
engine.  It is intentionally conservative: only literals and template text are
collected, code identifiers are ignored.
"""
from __future__ import annotations

import io
import json
import re
import sys
import tokenize
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CN_RE = re.compile(r"[\u4e00-\u9fff]")
QUOTED_RE = re.compile(r"(`[^`]*`|\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')")
TAG_TEXT_RE = re.compile(r">\s*([^<>]*?)\s*<")


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _valid(s: str) -> bool:
    return bool(CN_RE.search(s)) and 0 < len(s) <= 400


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _from_web(text: str) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for m in QUOTED_RE.finditer(text):
        raw = m.group(1)[1:-1]
        raw = raw.replace("\\n", " ").replace("\\'", "'").replace('\\"', '"')
        s = _clean(raw)
        if _valid(s):
            found.append((s, _line_of(text, m.start())))
    for m in TAG_TEXT_RE.finditer(text):
        s = _clean(m.group(1))
        if s and "{{" not in s and "}}" not in s and _valid(s):
            found.append((s, _line_of(text, m.start())))
    return found


def _from_python(path: Path, text: str) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type != tokenize.STRING:
                continue
            raw = tok.string
            # Strip string prefixes and quotes while keeping the content.
            raw = re.sub(r"^[rRuUbBfF]+", "", raw)
            if raw.startswith(("'''", '"""')):
                raw = raw[3:-3]
            elif len(raw) >= 2:
                raw = raw[1:-1]
            s = _clean(raw)
            if _valid(s):
                found.append((s, tok.start[0]))
    except (tokenize.TokenError, IndentationError):
        for m in QUOTED_RE.finditer(text):
            s = _clean(m.group(1)[1:-1])
            if _valid(s):
                found.append((s, _line_of(text, m.start())))
    return found


def main() -> int:
    targets: list[Path] = []
    for pattern in ("platform/frontend/src/**/*.vue", "platform/frontend/src/**/*.js", "platform/backend/**/*.py"):
        targets.extend(ROOT.glob(pattern))

    entries: dict[str, dict] = defaultdict(lambda: {"count": 0, "files": []})
    for path in sorted(set(targets)):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if path.suffix == ".py":
            found = _from_python(path, text)
        else:
            found = _from_web(text)
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        for s, line in found:
            e = entries[s]
            e["count"] += 1
            location = f"{rel}:{line}"
            if location not in e["files"]:
                e["files"].append(location)

    out = ROOT / "scripts" / "i18n_strings.json"
    payload = [
        {"zh": k, "count": v["count"], "files": v["files"]}
        for k, v in sorted(entries.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
    ]
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"extracted {len(payload)} unique strings -> {out}")
    for item in payload[:15]:
        print(f"  {item['count']:>3}  {item['zh'][:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

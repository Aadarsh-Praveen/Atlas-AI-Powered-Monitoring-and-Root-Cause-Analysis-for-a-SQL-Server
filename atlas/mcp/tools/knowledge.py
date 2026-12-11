"""Search and read ShopLite's knowledge: the runbook and the data contracts. knowledge/ ONLY.

Atlas's reach is limited to knowledge/ (docs/phase-6-atlas-first-slice.md, A4):
it must never see incidents/ (the injector and its answers), the ground truth,
or anything else in the repo. Enforced here three ways:
  - only files whose REAL path (symlinks resolved) is inside knowledge/;
  - symlinks are never followed, not even ones that point back inside;
  - a path given by the model (knowledge_read) is refused if absolute or if it
    contains "..", before anything is opened.
Plain text search (no embeddings, no index service): small, exact, auditable.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .base import ToolError, evidence, tool

REPO_ROOT = Path(__file__).resolve().parents[3]
KNOWLEDGE_DIR = REPO_ROOT / "knowledge"
SUFFIXES = {".md", ".yml", ".yaml", ".txt"}
MAX_SECTION_CHARS = 8000
SNIPPET_CHARS = 500
STOP_WORDS = set("""a an and are as at be by for from has have in is it its of on or that the this to was were
what when where which who why with how not no do does did can""".split())
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def knowledge_files(root: Path = KNOWLEDGE_DIR, exclude: tuple[str, ...] = ()) -> list[Path]:
    """Every readable knowledge file, relative to root. No symlinks, nothing outside root,
    nothing in `exclude` (paths relative to root, from ATLAS_KNOWLEDGE_EXCLUDE)."""
    root = root.resolve()
    found = []
    for directory, subdirectories, files in os.walk(root, followlinks=False):
        here = Path(directory)
        # Don't descend into symlinked folders (os.walk lists them; followlinks=False only
        # stops it entering them, so drop them explicitly and say why in one place).
        subdirectories[:] = [d for d in subdirectories if not (here / d).is_symlink()]
        for name in files:
            path = here / name
            if path.is_symlink() or path.suffix.lower() not in SUFFIXES:
                continue
            if not _inside(path, root):
                continue
            relative = path.relative_to(root)
            if relative.as_posix() in exclude:
                continue
            found.append(relative)
    return sorted(found)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=True).relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def safe_path(relative: str, root: Path = KNOWLEDGE_DIR) -> Path:
    """A model-given path, checked BEFORE opening anything."""
    if not relative or relative.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", relative):
        raise ToolError("knowledge_read: give a path relative to knowledge/, e.g. runbooks/shoplite-production.md")
    if ".." in Path(relative).parts:
        raise ToolError("knowledge_read: '..' isn't allowed: only files inside knowledge/ can be read")
    candidate = root / relative
    # Every step INSIDE knowledge/ (not the folders above it: the repo's own path may
    # well contain a symlink, e.g. on macOS) must be a real file or folder.
    parts = Path(relative).parts
    if any((root.joinpath(*parts[:i])).is_symlink() for i in range(1, len(parts) + 1)):
        raise ToolError("knowledge_read: symbolic links aren't followed")
    if candidate.suffix.lower() not in SUFFIXES or not candidate.is_file() or not _inside(candidate, root):
        raise ToolError(f"knowledge_read: no knowledge file {relative!r} (see knowledge_search for names)")
    return candidate


def sections(text: str) -> list[dict]:
    """Split a document at its Markdown headings (a YAML file is one section)."""
    out, current = [], {"heading": "(top)", "line": 1, "lines": []}
    for number, line in enumerate(text.splitlines(), start=1):
        match = HEADING.match(line)
        if match:
            if current["lines"]:
                out.append(current)
            current = {"heading": match.group(2).strip(), "line": number, "lines": [line]}
        else:
            current["lines"].append(line)
    if current["lines"]:
        out.append(current)
    for s in out:
        s["text"] = "\n".join(s.pop("lines"))
    return out


def terms(query: str) -> list[str]:
    words = re.findall(r"[a-z0-9_]+", query.lower())
    return [w for w in words if len(w) >= 3 and w not in STOP_WORDS]


def search(query: str, top: int, root: Path = KNOWLEDGE_DIR, exclude: tuple[str, ...] = ()) -> list[dict]:
    wanted = terms(query)
    if not wanted:
        raise ToolError("knowledge_search: give a few specific words (e.g. 'log backup failed SAS')")
    results = []
    for relative in knowledge_files(root, exclude):
        text = (root / relative).read_text(encoding="utf-8", errors="replace")
        for section in sections(text):
            lower, heading = section["text"].lower(), section["heading"].lower()
            hits = {t: lower.count(t) for t in wanted}
            matched = [t for t, n in hits.items() if n]
            if not matched:
                continue
            # More distinct terms matter more than repeats; a heading match counts extra.
            score = len(matched) * 10 + sum(min(n, 5) for n in hits.values()) + 5 * sum(t in heading for t in wanted)
            first = min(lower.find(t) for t in matched)
            start = max(0, first - 150)
            results.append({"file": relative.as_posix(), "heading": section["heading"], "line": section["line"],
                            "score": score, "matched_terms": matched,
                            "snippet": section["text"][start:start + SNIPPET_CHARS].strip()})
    results.sort(key=lambda r: (-r["score"], r["file"], r["line"]))
    return results[:top + 1]


@tool("knowledge_search", "knowledge", """
Search ShopLite's own knowledge (the production runbook: what runs where, schedules, jobs,
backups, the ETL and data contract, alerts and their first checks; and the vendor data contract)
for words, e.g. 'restore test log chain' or 'vendor freshness 36 hours'. Returns the best
matching sections (file, heading, line, snippet). Then read a section with knowledge_read.
Only knowledge/ is searched.""",
      {"query": {"type": "string", "minLength": 3, "maxLength": 200},
       "top": {"type": "integer", "minimum": 1, "maximum": 20, "description": "Default 5."}},
      required=["query"])
def knowledge_search(ctx, query: str, top: int = 5) -> dict:
    root = ctx.cache.get("knowledge_root", KNOWLEDGE_DIR)          # tests point it at a temporary folder
    exclude = ctx.settings.knowledge_exclude
    return evidence("knowledge_search", search(query, top, root, exclude), source="knowledge/", limit=top, query=query)


@tool("knowledge_read", "knowledge", """
Read one knowledge file, or one section of it by heading (as knowledge_search showed it):
e.g. path 'runbooks/shoplite-production.md', heading '14. Backups and restores (Phase 4)'.
Long sections are cut at 8000 characters.""",
      {"path": {"type": "string", "maxLength": 200}, "heading": {"type": "string", "maxLength": 200}},
      required=["path"])
def knowledge_read(ctx, path: str, heading: str | None = None) -> dict:
    root = ctx.cache.get("knowledge_root", KNOWLEDGE_DIR)
    if Path(path).as_posix().strip("/") in ctx.settings.knowledge_exclude:
        raise ToolError(f"knowledge_read: no knowledge file {path!r} (see knowledge_search for names)")
    text = safe_path(path, root).read_text(encoding="utf-8", errors="replace")
    if heading:
        chosen = [s for s in sections(text) if s["heading"].lower() == heading.lower()]
        if not chosen:
            raise ToolError(f"knowledge_read: no heading {heading!r} in {path}")
        text = chosen[0]["text"]
    cut = len(text) > MAX_SECTION_CHARS
    return evidence("knowledge_read", [{"file": path, "heading": heading, "text": text[:MAX_SECTION_CHARS]}],
                    source="knowledge/", text_truncated=cut, full_chars=len(text), max_text=MAX_SECTION_CHARS)

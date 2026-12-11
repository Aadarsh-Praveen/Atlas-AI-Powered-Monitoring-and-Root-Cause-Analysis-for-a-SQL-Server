"""The structured answer keys (incidents/scenarios/answer_keys.yml), loaded and checked (Phase 9, B2).

Checks, so a bad key fails before scoring:
  - every incident in the catalog has a key, and every key is a catalog incident;
  - every category and fix class a key names exists;
  - every pattern compiles (case-insensitive);
  - every evidence tool is a real Atlas tool: read from atlas/mcp/tools/*.py as TEXT. The evaluation
    may read Atlas's source; Atlas never reads anything here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from incidents.eval.catalog import INCIDENTS_DIR, Catalog

KEYS_FILE = INCIDENTS_DIR / "scenarios" / "answer_keys.yml"
ATLAS_TOOLS_DIR = INCIDENTS_DIR.parent / "atlas" / "mcp" / "tools"


class KeyError_(ValueError):
    """The answer keys are wrong; the message lists every problem."""


@dataclass(frozen=True)
class IncidentKey:
    name: str
    category: str
    key_objects: tuple[re.Pattern, ...]
    evidence_tools: frozenset[str]
    fix_classes: tuple[str, ...]


@dataclass(frozen=True)
class Keys:
    categories: dict[str, tuple[re.Pattern, ...]]
    fix_classes: dict[str, tuple[re.Pattern, ...]]
    incidents: dict[str, IncidentKey]
    no_fault: tuple[re.Pattern, ...]


def atlas_tool_names(tools_dir: Path = ATLAS_TOOLS_DIR) -> set[str]:
    names = set()
    for path in tools_dir.glob("*.py"):
        names |= set(re.findall(r'^@tool\("([a-z_]+)"', path.read_text(encoding="utf-8"), re.M))
    return names


def _compile(patterns, where: str, problems: list) -> tuple[re.Pattern, ...]:
    compiled = []
    for p in patterns or []:
        try:
            compiled.append(re.compile(p, re.IGNORECASE))
        except re.error as error:
            problems.append(f"{where}: pattern {p!r} doesn't compile ({error})")
    if not compiled:
        problems.append(f"{where}: no patterns")
    return tuple(compiled)


def load(catalog: Catalog, path: Path = KEYS_FILE, tools_dir: Path = ATLAS_TOOLS_DIR) -> Keys:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    problems: list[str] = []
    categories = {name: _compile(p, f"category {name}", problems) for name, p in (data.get("categories") or {}).items()}
    fixes = {name: _compile(p, f"fix class {name}", problems) for name, p in (data.get("fix_classes") or {}).items()}
    tools = atlas_tool_names(tools_dir)
    incidents = {}
    entries = data.get("incidents") or {}
    for name in sorted(set(catalog.incidents) - set(entries)):
        problems.append(f"{name}: a catalog incident without an answer key")
    for name, raw in entries.items():
        if name not in catalog.incidents:
            problems.append(f"{name}: not a catalog incident")
            continue
        raw = raw or {}
        if raw.get("category") not in categories:
            problems.append(f"{name}: unknown category {raw.get('category')!r}")
        for fix in raw.get("fix_classes") or []:
            if fix not in fixes:
                problems.append(f"{name}: unknown fix class {fix!r}")
        if not raw.get("fix_classes"):
            problems.append(f"{name}: no fix classes")
        unknown = sorted(set(raw.get("evidence_tools") or []) - tools)
        if unknown:
            problems.append(f"{name}: not Atlas tools: {', '.join(unknown)}")
        if not raw.get("evidence_tools"):
            problems.append(f"{name}: no evidence tools")
        incidents[name] = IncidentKey(name, raw.get("category"), _compile(raw.get("key_objects"), f"{name} key_objects",
                                                                          problems),
                                      frozenset(raw.get("evidence_tools") or ()), tuple(raw.get("fix_classes") or ()))
    no_fault = _compile(data.get("no_fault"), "no_fault", problems)
    if problems:
        raise KeyError_("The answer keys have problems:\n- " + "\n- ".join(problems))
    return Keys(categories, fixes, incidents, no_fault)

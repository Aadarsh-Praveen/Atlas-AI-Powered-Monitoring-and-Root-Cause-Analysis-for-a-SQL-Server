"""The scenario catalog (incidents/eval/scenarios.yml), loaded and checked (Phase 9, A2).

Checks, so a bad catalog fails before any run:
  - every incident is one the injector has (read from incidents/scenarios/*.py as TEXT, never
    imported: the evaluation doesn't load the injector's code into its own process);
  - every incident the injector has is in the catalog (nothing silently left out);
  - warm-up < minutes <= the incident's own maximum;
  - local mode is auto, assisted or prod-only;
  - no phrasing names a cause: CAUSE_WORDS, matched as whole words ("catalog" isn't "log"),
    case-insensitive; two or three phrasings per incident, at least three controls.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

EVAL_DIR = Path(__file__).resolve().parent
INCIDENTS_DIR = EVAL_DIR.parent
CATALOG_FILE = EVAL_DIR / "scenarios.yml"
SCENARIOS_DIR = INCIDENTS_DIR / "scenarios"

LOCAL_MODES = ("auto", "assisted", "prod-only")
AFTER_START = ("run_etl",)

# Words that would tell Atlas the cause. A phrasing describes what someone SEES (slow, failing,
# stale, out of space), never why. Whole words, any case; stems cover plurals ("locks", "indexes").
CAUSE_WORDS = [
    r"block\w*", r"lock\w*", r"deadlock\w*", r"index\w*", r"plans?", r"query store", r"regress\w*",
    r"logs?", r"transaction\w*", r"cpu", r"credits?", r"crawl\w*", r"bots?", r"schema\w*", r"columns?",
    r"renam\w*", r"flags?", r"feature", r"dependenc\w*", r"etl", r"procedures?", r"jobs?", r"stale",
    r"vendor\w*", r"feed\w*", r"ssms", r"sessions?", r"waits?", r"injector", r"incident",
]
CAUSE_PATTERN = re.compile(r"\b(" + "|".join(CAUSE_WORDS) + r")\b", re.IGNORECASE)


class CatalogError(ValueError):
    """The catalog is wrong; the message lists every problem."""


@dataclass(frozen=True)
class Scenario:
    name: str
    local: str
    minutes: int
    warmup: int
    window: int
    phrasings: tuple[str, ...]
    alert: str | None = None
    after_start: str | None = None


@dataclass(frozen=True)
class Catalog:
    incidents: dict[str, Scenario]
    control_phrasings: tuple[str, ...]
    control_window: int
    max_minutes: dict[str, int] = field(default_factory=dict)

    def runnable(self, where: str) -> list[Scenario]:
        """The incidents this place can run: local = auto and assisted; prod = all."""
        return [s for s in self.incidents.values() if where == "prod" or s.local != "prod-only"]


def injector_incidents(scenarios_dir: Path = SCENARIOS_DIR) -> dict[str, int]:
    """name -> max_minutes, read from the scenario files' text."""
    found = {}
    for path in sorted(scenarios_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        name = re.search(r'^\s+name\s*=\s*"([a-z0-9-]+)"', text, re.M)
        limit = re.search(r"^\s+max_minutes\s*=\s*(\d+)", text, re.M)
        if name and limit:
            found[name.group(1)] = int(limit.group(1))
    return found


def cause_words_in(text: str) -> list[str]:
    return sorted({m.group(0).lower() for m in CAUSE_PATTERN.finditer(text)})


def load(path: Path = CATALOG_FILE, scenarios_dir: Path = SCENARIOS_DIR) -> Catalog:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    known = injector_incidents(scenarios_dir)
    problems, incidents = [], {}

    entries = data.get("incidents") or {}
    for name in sorted(set(known) - set(entries)):
        problems.append(f"{name}: an injector incident missing from the catalog")
    for name, raw in entries.items():
        where = f"{name}:"
        if name not in known:
            problems.append(f"{where} not an injector incident (known: {', '.join(sorted(known))})")
            continue
        raw = raw or {}
        try:
            scenario = Scenario(name=name, local=raw.get("local"), minutes=int(raw.get("minutes", 0)),
                                warmup=int(raw.get("warmup", 0)), window=int(raw.get("window", 0)),
                                phrasings=tuple(raw.get("phrasings") or ()), alert=raw.get("alert"),
                                after_start=raw.get("after_start"))
        except (TypeError, ValueError):
            problems.append(f"{where} minutes, warmup and window must be whole numbers")
            continue
        if scenario.local not in LOCAL_MODES:
            problems.append(f"{where} local must be one of {', '.join(LOCAL_MODES)}")
        if scenario.after_start not in (None, *AFTER_START):
            problems.append(f"{where} after_start must be one of {', '.join(AFTER_START)}")
        if not 0 < scenario.minutes <= known[name]:
            problems.append(f"{where} minutes must be 1..{known[name]} (the incident's maximum)")
        if scenario.local != "prod-only" and not 0 <= scenario.warmup < scenario.minutes:
            problems.append(f"{where} warmup must be shorter than minutes")
        if scenario.window <= 0:
            problems.append(f"{where} window must be positive")
        if not 2 <= len(scenario.phrasings) <= 3:
            problems.append(f"{where} give two or three phrasings")
        problems += _phrasing_problems(where, scenario.phrasings)
        incidents[name] = scenario

    controls = data.get("controls") or {}
    control_phrasings = tuple(controls.get("phrasings") or ())
    if len(control_phrasings) < 3:
        problems.append("controls: give at least three phrasings")
    problems += _phrasing_problems("controls:", control_phrasings)

    if problems:
        raise CatalogError("The scenario catalog has problems:\n- " + "\n- ".join(problems))
    return Catalog(incidents, control_phrasings, int(controls.get("window", 30)), known)


def _phrasing_problems(where: str, phrasings) -> list[str]:
    problems = []
    for text in phrasings:
        if not isinstance(text, str) or len(text.strip()) < 8:
            problems.append(f"{where} phrasing {text!r} is too short")
            continue
        words = cause_words_in(text)
        if words:
            problems.append(f"{where} phrasing {text!r} names a cause ({', '.join(words)}): describe the effect")
    if len(set(phrasings)) != len(phrasings):
        problems.append(f"{where} phrasings repeat")
    return problems

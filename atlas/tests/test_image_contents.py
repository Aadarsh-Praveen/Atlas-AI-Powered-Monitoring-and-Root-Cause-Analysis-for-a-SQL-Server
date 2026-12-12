"""The Atlas image carries everything its code imports. Production, 2026-12-12: vendor_contract_check
failed with "No module named 'contract'" because the image didn't contain server/etl/contract.py.

This test builds the image's file tree WITHOUT Docker: it reads atlas/Dockerfile's COPY lines and the
build's allow-list (atlas/Dockerfile.dockerignore), copies exactly those files into a temporary
folder, and imports every Atlas module there in a fresh Python process (isolated: the repo itself
isn't on its path), plus what tools load at run time (the ETL's contract, knowledge/). The packages
are the venv's, i.e. requirements.txt's, as in the image. No Docker, no network, no .env.

    .venv/bin/python -m pytest atlas/tests -m "not integration" -q      (from the repo root)
"""

import fnmatch
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "atlas" / "Dockerfile"
IGNORE = REPO_ROOT / "atlas" / "Dockerfile.dockerignore"


def build_context() -> list[str]:
    """Repo files the build may see: the allow-list's rules, in order (the last matching rule wins)."""
    rules = [line.strip() for line in IGNORE.read_text().splitlines() if line.strip() and not line.startswith("#")]
    seen = []
    for path in REPO_ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        relative = path.relative_to(REPO_ROOT).as_posix()
        included = False
        for rule in rules:
            negate, pattern = rule.startswith("!"), rule.lstrip("!").rstrip("/")
            pattern = pattern[3:] if pattern.startswith("**/") else pattern
            hit = (fnmatch.fnmatch(relative, pattern) or relative.startswith(pattern + "/")
                   or any(fnmatch.fnmatch(part, pattern) for part in relative.split("/")) if rule.startswith(("**/", "!**/")) or "/" not in pattern and "*" in pattern
                   else fnmatch.fnmatch(relative, pattern) or relative.startswith(pattern + "/"))
            if hit:
                included = negate
        if included:
            seen.append(relative)
    return seen


def copies() -> list[tuple[str, str]]:
    """atlas/Dockerfile's COPY instructions (source, destination), the requirements layer excepted."""
    out = []
    for line in DOCKERFILE.read_text().splitlines():
        if line.startswith("COPY ") and "--from" not in line:
            source, destination = line.split()[1:3]
            if not source.endswith("requirements.txt"):
                out.append((source.rstrip("/"), destination.rstrip("/")))
    return out


def image_tree(tmp_path: Path) -> Path:
    context = set(build_context())
    root = tmp_path / "app"
    for source, destination in copies():
        files = [f for f in context if f == source or f.startswith(source + "/")]
        assert files, f"COPY {source}: nothing from it is in the build context (atlas/Dockerfile.dockerignore)"
        for relative in files:
            target = root / destination / relative[len(source):].lstrip("/") if relative != source else root / destination
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / relative, target)
    return root


def test_the_build_context_keeps_secrets_and_tests_out():
    context = build_context()
    assert not [f for f in context if f.split("/")[-1].startswith(".env")]
    assert not [f for f in context if f.startswith(("atlas/tests/", "atlas/dashboard/", "atlas/setup/"))]
    assert "server/etl/contract.py" in context and "tools/envconfig.py" in context


def test_every_atlas_module_and_runtime_dependency_imports_in_the_image_tree(tmp_path):
    root = image_tree(tmp_path)
    modules = sorted(".".join(p.relative_to(root).with_suffix("").parts) for p in (root / "atlas").rglob("*.py")
                     if p.name != "__main__.py")
    script = f"""
import importlib, sys
sys.path.insert(0, {str(root)!r})
for name in {modules!r}:
    importlib.import_module(name)
from atlas.mcp.tools import REGISTRY, vendor
contract = vendor.contract_module()                               # what vendor_contract_check loads
rules = contract.load_contract(vendor.CONTRACT)                   # ... and the contract file it reads
assert str(vendor.CONTRACT).startswith({str(root)!r}), vendor.CONTRACT
assert len(REGISTRY) >= 20
print("ok", len({modules!r}), rules["version"])
"""
    done = subprocess.run([sys.executable, "-I", "-c", script], cwd=root, capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin", "LOAD_ROOT_ENV": "false", "ATLAS_ENVIRONMENT": "prod"})
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.startswith("ok ")

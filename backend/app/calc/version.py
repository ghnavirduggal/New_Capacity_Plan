"""ENGINE_VERSION: a label plus a hash of the code the calculation runs (review RB12-9).

A stored week snapshot is current only while its key matches (inputs fingerprint | today |
ENGINE_VERSION; RC9-11). The version used to be bumped by hand, guarded by five pinned plans
that many engine paths never reach, so an engine change could leave old numbers "current".
Now the version carries a hash of every module the engine and the input loader import
(found by reading their imports, so a new module is covered without a list to update).
Any edit to that code recalculates stored snapshots once on their next read; an edit that
does not change results (a comment) costs one recalculation and nothing else.

LABEL is for people reading a snapshot key; changing it is optional.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

LABEL = "2026-12-r12"
APP_DIR = Path(__file__).resolve().parents[1]          # backend/app
ROOTS = ("app.calc.engine", "app.calc.loader")


def _module_file(app_dir: Path, module: str) -> Path | None:
    """File for an ``app.*`` module name, or None when it is not part of the app."""
    parts = module.split(".")
    if not parts or parts[0] != "app":
        return None
    base = app_dir.joinpath(*parts[1:])
    for cand in (base.with_suffix(".py"), base / "__init__.py"):
        if cand.is_file():
            return cand
    return None


def _module_name(app_dir: Path, path: Path) -> str:
    rel = path.relative_to(app_dir).with_suffix("")
    parts = [p for p in rel.parts if p != "__init__"]
    return ".".join(["app", *parts])


def _imports(app_dir: Path, path: Path) -> set[str]:
    """``app.*`` modules imported by one file (absolute or relative imports)."""
    name = _module_name(app_dir, path)
    package = name if path.name == "__init__.py" else name.rsplit(".", 1)[0]
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names if a.name.startswith("app."))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            if not mod.startswith("app"):
                continue
            out.add(mod)
            # "from . import roles": the names may be submodules.
            out.update(f"{mod}.{a.name}" for a in node.names)
    return out


def engine_sources(app_dir: Path = APP_DIR, roots: tuple[str, ...] = ROOTS) -> list[Path]:
    """Every app module the roots import, directly or not, in a stable order."""
    seen: dict[str, Path] = {}
    todo = list(roots)
    while todo:
        mod = todo.pop()
        if mod in seen:
            continue
        path = _module_file(app_dir, mod)
        if path is None:
            continue
        seen[mod] = path
        parts = mod.split(".")
        todo.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        todo.extend(_imports(app_dir, path))
    return sorted(set(seen.values()), key=lambda p: p.relative_to(app_dir).as_posix())


def source_hash(app_dir: Path = APP_DIR, roots: tuple[str, ...] = ROOTS) -> str:
    h = hashlib.sha256()
    for path in engine_sources(app_dir, roots):
        h.update(path.relative_to(app_dir).as_posix().encode())
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:10]


ENGINE_VERSION = f"{LABEL}+{source_hash()}"

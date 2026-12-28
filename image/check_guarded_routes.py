"""Refuse a bench in which a request can go around a guard of site_blueprint.

Used by `image/Containerfile`. Frappe answers a whitelisted function under every module that
imports it. An entry of `override_whitelisted_methods` guards one of those paths, and another
application's entry for the same path can take its place. The check reads the source of the
installed applications, because their test modules answer requests too and cannot be imported
without their test libraries.
"""

import ast
import sys
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path
from typing import NamedTuple, cast

GUARDED_APPS = ("frappe", "erpnext", "hrms")


class Bindings(NamedTuple):
    """The names the applications' modules bind, as dotted paths."""

    bound: set[str]
    origins: dict[str, str]
    star_imports: list[tuple[str, str]]


def _read_overrides(apps: Path, app: str) -> dict[str, str]:
    """Return the handler of every method path the application overrides."""
    hooks = apps / app / app / "hooks.py"
    for node in ast.parse(hooks.read_text(encoding="utf-8")).body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if any(isinstance(target, ast.Name) and target.id == "override_whitelisted_methods" for target in targets):
            value = cast(ast.Assign | ast.AnnAssign, node).value
            if value is not None:
                return {str(path): str(handler) for path, handler in ast.literal_eval(value).items()}
    return {}


def _module_level(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Yield the statements that run on import, including those inside a condition or a try."""
    for node in body:
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for part in ("body", "orelse", "finalbody"):
            yield from _module_level(getattr(node, part, []))
        for handler in getattr(node, "handlers", []):
            yield from _module_level(handler.body)


def _read_bindings(apps: Path, names: set[str]) -> Bindings:
    """Read every module that mentions one of the names or imports everything from another."""
    found = Bindings(set(), {}, [])
    for app in GUARDED_APPS:
        for source in sorted((apps / app / app).rglob("*.py")):
            text = source.read_text(encoding="utf-8")
            if "import *" not in text and not any(name in text for name in names):
                continue
            parts = source.relative_to(apps / app).with_suffix("").parts
            package = ".".join(parts[:-1])
            module = package if parts[-1] == "__init__" else ".".join(parts)
            for node in _module_level(ast.parse(text).body):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found.bound.add(f"{module}.{node.name}")
                elif isinstance(node, ast.ImportFrom):
                    origin = resolve_name("." * node.level + (node.module or ""), package)
                    for alias in node.names:
                        if alias.name == "*":
                            found.star_imports.append((module, origin))
                        else:
                            found.origins[f"{module}.{alias.asname or alias.name}"] = f"{origin}.{alias.name}"
                elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            found.origins[f"{module}.{target.id}"] = f"{module}.{node.value.id}"
    return found


def _origin(path: str, origins: dict[str, str]) -> str:
    seen: set[str] = set()
    while path in origins and path not in seen:
        seen.add(path)
        path = origins[path]
    return path


def _all_paths(guarded: set[str], bindings: Bindings) -> set[str]:
    """Return every path that leads to a function with a guarded path."""
    paths = guarded | {_origin(path, bindings.origins) for path in guarded}
    while True:
        found = {path for path, origin in bindings.origins.items() if origin in paths}
        found |= {
            f"{module}.{path.rpartition('.')[2]}"
            for module, origin in bindings.star_imports
            for path in paths
            if path.rpartition(".")[0] == origin
        }
        if found <= paths:
            return paths
        paths |= found


def find_gaps(bench_dir: Path) -> list[str]:
    """Return one line for each guard that is missing, stale or different from its function's guard."""
    apps = bench_dir / "apps"
    guards = _read_overrides(apps, "site_blueprint")
    if not guards:
        raise ValueError("site_blueprint overrides no method")
    bindings = _read_bindings(apps, {path.rpartition(".")[2] for path in guards})
    gaps = [f"{path} has no guard" for path in _all_paths(set(guards), bindings) - set(guards)]
    gaps += [f"{path} is guarded and does not exist" for path in set(guards) - bindings.bound - set(bindings.origins)]
    gaps += [
        f"{path} has another guard than {_origin(path, bindings.origins)}"
        for path, handler in guards.items()
        if guards.get(_origin(path, bindings.origins), handler) != handler
    ]
    gaps += [
        f"{path} is overridden by {app} too"
        for app in GUARDED_APPS
        for path in _read_overrides(apps, app).keys() & guards
    ]
    return sorted(gaps)


def main(arguments: list[str]) -> int:
    if len(arguments) != 1:
        print("Usage: python3 check_guarded_routes.py <bench-dir>", file=sys.stderr)
        return 2
    gaps = find_gaps(Path(arguments[0]))
    for gap in gaps:
        print(gap, file=sys.stderr)
    return 1 if gaps else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

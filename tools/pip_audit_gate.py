"""Ejecuta pip-audit y aplica .pip-audit-ignore.toml sin debilitar el resto del escaneo.

Uso (igual que el CI):
    uv export --frozen --no-dev --no-emit-project --format requirements-txt > /tmp/req.txt
    python3 tools/pip_audit_gate.py /tmp/req.txt
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IGNORE = ROOT / ".pip-audit-ignore.toml"


def load_ignores(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    entries = data.get("vulnerability", [])
    if not isinstance(entries, list):
        raise SystemExit(f"{path}: [[vulnerability]] debe ser una lista")
    ignores: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict) or "id" not in entry or "package" not in entry:
            raise SystemExit(f"{path}: cada aviso necesita id y package")
        aliases = entry.get("aliases", [])
        ignores.append(
            {
                "id": str(entry["id"]),
                "aliases": [str(alias) for alias in aliases],
                "package": str(entry["package"]).lower(),
                "statement": str(entry.get("statement", "")).strip(),
            }
        )
    return ignores


def _ids_for(ignore: dict[str, Any]) -> set[str]:
    return {ignore["id"], *ignore["aliases"]}


def match_ignore(package: str, vuln: dict[str, Any], ignores: list[dict[str, Any]]) -> dict[str, Any] | None:
    found = {str(vuln.get("id", "")), *[str(alias) for alias in vuln.get("aliases", [])]}
    package = package.lower()
    for ignore in ignores:
        if ignore["package"] == package and found & _ids_for(ignore):
            return ignore
    return None


def classify(report: dict[str, Any], ignores: list[dict[str, Any]]) -> tuple[list[str], list[str], list[str]]:
    """Devuelve (bloqueantes, tolerados sin parche, ignores caducados porque ya hay parche)."""
    blocking: list[str] = []
    tolerated: list[str] = []
    stale: list[str] = []
    seen_ignores: set[str] = set()

    for dep in report.get("dependencies", []):
        name = str(dep.get("name", ""))
        version = str(dep.get("version", ""))
        for vuln in dep.get("vulns", []):
            vuln_id = str(vuln.get("id", ""))
            fixes = [str(item) for item in vuln.get("fix_versions", [])]
            ignore = match_ignore(name, vuln, ignores)
            label = f"{name} {version} {vuln_id}"
            if ignore is None:
                blocking.append(
                    label + (f" (fix: {', '.join(fixes)})" if fixes else " (sin parche publicado)")
                )
                continue
            seen_ignores.add(ignore["id"])
            if fixes:
                stale.append(f"{label}: ya hay parche ({', '.join(fixes)}); quitar {ignore['id']} del ignore")
            else:
                tolerated.append(label)

    unused = [ignore["id"] for ignore in ignores if ignore["id"] not in seen_ignores]
    return blocking, tolerated, stale + [f"{item}: el ignore ya no aplica; eliminarlo" for item in unused]


def run_pip_audit(requirements: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "uvx",
            "pip-audit",
            "-r",
            str(requirements),
            "--strict",
            "--disable-pip",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        sys.stderr.write(proc.stderr)
        raise SystemExit(proc.returncode)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"pip-audit no devolvió JSON: {exc}") from exc
    if not isinstance(report, dict):
        raise SystemExit("pip-audit JSON inesperado")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("requirements", type=Path)
    parser.add_argument("--ignore-file", type=Path, default=DEFAULT_IGNORE)
    args = parser.parse_args(argv)

    ignores = load_ignores(args.ignore_file)
    report = run_pip_audit(args.requirements)
    blocking, tolerated, stale = classify(report, ignores)

    if tolerated:
        print("Avisos tolerados (sin parche publicado):")
        for item in tolerated:
            print(f"  {item}")
    if stale:
        print("Ignores de pip-audit caducados:")
        for item in stale:
            print(f"  {item}")
    if blocking:
        print("Vulnerabilidades que siguen bloqueando pip-audit:")
        for item in blocking:
            print(f"  {item}")
    if blocking or stale:
        return 1
    if not tolerated:
        print("pip-audit: sin vulnerabilidades conocidas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""El gate de pip-audit tolera solo avisos sin parche documentados, y el de Pillow no es alcanzable."""

from __future__ import annotations

import ast
import tomllib
from importlib.metadata import requires
from pathlib import Path

from tools.pip_audit_gate import classify, load_ignores

ROOT = Path(__file__).resolve().parents[2]
IGNORE_FILE = ROOT / ".pip-audit-ignore.toml"
PILLOW_CVE = "CVE-2026-137940"


def test_ignore_file_documents_the_unfixed_pillow_advisory():
    ignores = load_ignores(IGNORE_FILE)
    assert ignores
    pillow = next(item for item in ignores if item["id"] == PILLOW_CVE)
    assert pillow["package"] == "pillow"
    assert "GHSA-rr9w-vmjp-9cg9" in pillow["aliases"]
    assert "ImageMath" in pillow["statement"]
    assert "13.1.0" in pillow["statement"]


def test_workflows_run_the_gate_instead_of_raw_pip_audit():
    for relative in (".github/workflows/ci.yml", ".github/workflows/nightly.yml"):
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "python3 tools/pip_audit_gate.py /tmp/req.txt" in text
        assert "uvx pip-audit" not in text


def test_gate_tolerates_only_unfixed_ignored_findings():
    ignores = [
        {
            "id": PILLOW_CVE,
            "aliases": ["GHSA-rr9w-vmjp-9cg9"],
            "package": "pillow",
            "statement": "unfixed",
        }
    ]
    report = {
        "dependencies": [
            {
                "name": "pillow",
                "version": "13.0.0",
                "vulns": [{"id": PILLOW_CVE, "aliases": ["GHSA-rr9w-vmjp-9cg9"], "fix_versions": []}],
            }
        ]
    }
    blocking, tolerated, stale = classify(report, ignores)
    assert blocking == []
    assert tolerated == ["pillow 13.0.0 CVE-2026-137940"]
    assert stale == []


def test_gate_fails_when_an_ignored_advisory_gets_a_fix():
    ignores = [{"id": PILLOW_CVE, "aliases": [], "package": "pillow", "statement": ""}]
    report = {
        "dependencies": [
            {
                "name": "pillow",
                "version": "13.0.0",
                "vulns": [{"id": PILLOW_CVE, "aliases": [], "fix_versions": ["13.1.0"]}],
            }
        ]
    }
    blocking, tolerated, stale = classify(report, ignores)
    assert blocking == []
    assert tolerated == []
    assert stale and "13.1.0" in stale[0]


def test_gate_still_fails_on_unrelated_findings():
    ignores = [{"id": PILLOW_CVE, "aliases": [], "package": "pillow", "statement": ""}]
    report = {
        "dependencies": [
            {
                "name": "pillow",
                "version": "13.0.0",
                "vulns": [{"id": PILLOW_CVE, "aliases": [], "fix_versions": []}],
            },
            {
                "name": "example",
                "version": "1.0.0",
                "vulns": [{"id": "CVE-2099-1", "aliases": [], "fix_versions": ["1.0.1"]}],
            },
        ]
    }
    blocking, tolerated, stale = classify(report, ignores)
    assert blocking == ["example 1.0.0 CVE-2099-1 (fix: 1.0.1)"]
    assert tolerated == ["pillow 13.0.0 CVE-2026-137940"]
    assert stale == []


def test_gate_fails_when_an_ignore_no_longer_matches_any_finding():
    ignores = [{"id": PILLOW_CVE, "aliases": [], "package": "pillow", "statement": ""}]
    blocking, tolerated, stale = classify({"dependencies": []}, ignores)
    assert blocking == []
    assert tolerated == []
    assert stale and "ya no aplica" in stale[0]


def test_pillow_is_only_pulled_in_by_weasyprint():
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    dependents = [
        package["name"]
        for package in lock["package"]
        if any(dep.get("name") == "pillow" for dep in package.get("dependencies", []))
    ]
    assert dependents == ["weasyprint"]
    weasy_reqs = requires("weasyprint") or []
    assert any(req.lower().startswith("pillow") for req in weasy_reqs)


def test_application_and_weasyprint_do_not_use_imagemath():
    app_hits = _python_files_mentioning(ROOT / "app", "ImageMath")
    assert app_hits == []
    import weasyprint

    weasy_hits = _python_files_mentioning(Path(weasyprint.__file__).parent, "ImageMath")
    assert weasy_hits == []


def _python_files_mentioning(root: Path, needle: str) -> list[str]:
    hits: list[str] = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if needle in text:
            hits.append(path.relative_to(root).as_posix())
            continue
        tree = ast.parse(text)
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(needle in name for name in names):
                hits.append(path.relative_to(root).as_posix())
    return hits

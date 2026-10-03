from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.reports.conventional import parse_commit_message, section_for_type


@pytest.mark.parametrize(
    ("message", "type_", "scope", "breaking", "section"),
    [
        ("feat(api): nuevo endpoint", "feat", "api", False, "feat"),
        ("fix!: cambia el contrato", "fix", None, True, "fix"),
        ("perf: más rápido", "perf", None, False, "perf"),
        ("ci: pipeline", "ci", None, False, "build"),
        ("style: formato", "style", None, False, "chore"),
        ("unknown: algo", "unknown", None, False, "other"),
        ("Actualiza el README", None, None, False, "other"),
    ],
)
def test_parse_cabeceras(message, type_, scope, breaking, section):
    parsed = parse_commit_message(message)
    assert (parsed.type, parsed.scope, parsed.breaking, parsed.section) == (type_, scope, breaking, section)


def test_breaking_change_en_el_cuerpo():
    parsed = parse_commit_message("refactor: limpia\n\nBREAKING CHANGE: elimina la opción X")
    assert parsed.breaking
    assert parsed.breaking_note == "elimina la opción X"


def test_merge_de_pr_usa_el_cuerpo_como_titulo():
    parsed = parse_commit_message("Merge pull request #42 from octo/feature\n\nfeat(ui): botón nuevo")
    assert parsed.pr_number == 42
    assert parsed.type == "feat"
    assert parsed.description == "botón nuevo"


def test_squash_con_numero_de_pr():
    parsed = parse_commit_message("fix: arreglo (#7)")
    assert parsed.pr_number == 7
    assert parsed.description == "arreglo"


def test_merge_de_rama_es_ruido():
    assert parse_commit_message("Merge branch 'main' into feat").is_merge_noise
    assert parse_commit_message("Merge remote-tracking branch 'origin/main'").is_merge_noise


def test_section_for_type():
    assert section_for_type("FEATURE") == "feat"
    assert section_for_type(None) == "other"


@given(st.text(max_size=300))
def test_nunca_lanza_excepciones(message):
    parsed = parse_commit_message(message)
    assert parsed.section in {
        "feat",
        "fix",
        "perf",
        "refactor",
        "docs",
        "test",
        "build",
        "chore",
        "revert",
        "other",
    }

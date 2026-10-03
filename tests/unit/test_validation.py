"""Validación de identificadores GitHub (owner/repo/ref) y parsing de 'owner/repo'."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.github.validation import InvalidRepositoryRef, check_ref, parse_full_name, quote_ref


@pytest.mark.parametrize(
    "ref", ["main", "v1.2.3", "feature/login", "release-2026.09", "a1b2c3d", "v1.0.0+build"]
)
def test_refs_validas(ref):
    assert check_ref(ref) == ref


@pytest.mark.parametrize(
    "ref",
    [
        "",
        "../main",
        "main..v2",
        "/main",
        "main/",
        "-rf",
        ".hidden",
        "a//b",
        "x.lock",
        "a b",
        "a?b",
        "a#b",
        "a%2Fb",
    ],
)
def test_refs_invalidas(ref):
    with pytest.raises(InvalidRepositoryRef):
        check_ref(ref)


def test_quote_ref_mantiene_barras():
    assert quote_ref("feature/x+y") == "feature/x%2By"


def test_parse_full_name():
    assert parse_full_name(" octo/demo ") == ("octo", "demo")
    for bad in ["octo", "a/b/c", "../x", "octo/"]:
        with pytest.raises(InvalidRepositoryRef):
            parse_full_name(bad)


@given(st.text(max_size=60))
def test_ninguna_ref_aceptada_puede_reescribir_la_url(value):
    try:
        ref = check_ref(value)
    except InvalidRepositoryRef:
        return
    assert ".." not in ref
    assert not any(c in ref for c in "?#% \\\n\t")
    assert not ref.startswith("/")

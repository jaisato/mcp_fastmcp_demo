"""Parser de Conventional Commits (https://www.conventionalcommits.org)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_HEADER_RE = re.compile(
    r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^()\r\n]{1,60})\))?(?P<bang>!)?:[ \t]*(?P<desc>\S.*)$"
)
_BREAKING_RE = re.compile(r"^BREAKING[ -]CHANGE:[ \t]*(?P<note>.+)$", re.MULTILINE)
_MERGE_PR_RE = re.compile(r"^Merge pull request #(?P<num>\d+) from \S+")
_SQUASH_PR_RE = re.compile(r"\(#(?P<num>\d+)\)\s*$")
_MERGE_BRANCH_RE = re.compile(r"^Merge (?:remote-tracking )?branch\b")

SECTION_TITLES: dict[str, str] = {
    "feat": "Nuevas funcionalidades",
    "fix": "Correcciones",
    "perf": "Rendimiento",
    "refactor": "Refactorización",
    "docs": "Documentación",
    "test": "Tests",
    "build": "Build y CI",
    "chore": "Mantenimiento",
    "revert": "Reversiones",
    "other": "Otros cambios",
}
_TYPE_TO_SECTION = {
    "feat": "feat",
    "feature": "feat",
    "fix": "fix",
    "bugfix": "fix",
    "hotfix": "fix",
    "security": "fix",
    "perf": "perf",
    "refactor": "refactor",
    "docs": "docs",
    "doc": "docs",
    "test": "test",
    "tests": "test",
    "build": "build",
    "ci": "build",
    "deps": "build",
    "chore": "chore",
    "style": "chore",
    "revert": "revert",
}


def section_for_type(ctype: str | None) -> str:
    return _TYPE_TO_SECTION.get((ctype or "").lower(), "other")


@dataclass(frozen=True)
class ParsedCommit:
    title: str
    type: str | None
    section: str
    scope: str | None
    description: str
    breaking: bool
    breaking_note: str | None
    pr_number: int | None
    is_merge_noise: bool


def parse_commit_message(message: str) -> ParsedCommit:
    lines = (message or "").strip().splitlines()
    header = lines[0].strip() if lines else ""
    body = "\n".join(lines[1:]).strip()
    pr_number: int | None = None

    merge = _MERGE_PR_RE.match(header)
    if merge:
        pr_number = int(merge.group("num"))
        # En merges de PR el título real es la primera línea no vacía del cuerpo.
        body_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        header = body_lines[0] if body_lines else header
        body = "\n".join(body_lines[1:])
    elif _MERGE_BRANCH_RE.match(header):
        return ParsedCommit(header, None, "other", None, header, False, None, None, True)

    squash = _SQUASH_PR_RE.search(header)
    if squash:
        if pr_number is None:
            pr_number = int(squash.group("num"))
        header = _SQUASH_PR_RE.sub("", header).rstrip()

    match = _HEADER_RE.match(header)
    breaking_match = _BREAKING_RE.search(body)
    breaking_note = breaking_match.group("note").strip() if breaking_match else None
    if match:
        ctype = match.group("type").lower()
        description = match.group("desc").strip()
        breaking = bool(match.group("bang")) or breaking_match is not None
        section = _TYPE_TO_SECTION.get(ctype, "other")
        return ParsedCommit(
            title=header,
            type=ctype,
            section=section,
            scope=match.group("scope"),
            description=description,
            breaking=breaking,
            breaking_note=breaking_note or (description if breaking else None),
            pr_number=pr_number,
            is_merge_noise=False,
        )
    return ParsedCommit(
        title=header,
        type=None,
        section="other",
        scope=None,
        description=header,
        breaking=breaking_match is not None,
        breaking_note=breaking_note,
        pr_number=pr_number,
        is_merge_noise=False,
    )

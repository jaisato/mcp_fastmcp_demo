"""Cron sintácticamente válido pero sin ninguna fecha posible (auditoría semanal de Codex del 1-11)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.services.errors import ValidationFailed
from app.services.schedules import next_runs, validate_cron
from tests.support import FULL, auth

IMPOSSIBLE = ["0 0 31 2 *", "0 0 31 4 *", "0 0 30 2 *", "0 0 31 4,6,9,11 *"]


@pytest.mark.parametrize("cron", IMPOSSIBLE)
def test_impossible_calendar_dates_are_validation_errors(cron):
    with pytest.raises(ValidationFailed, match="ninguna fecha posible"):
        next_runs(cron, "UTC", datetime(2026, 11, 1, tzinfo=UTC))


def test_schedule_validation_rejects_impossible_date():
    with pytest.raises(ValidationFailed, match="ninguna fecha posible"):
        validate_cron("0 0 31 2 *", "Europe/Madrid")


def test_sparse_leap_day_schedule_remains_valid():
    assert next_runs("0 0 29 2 *", "UTC", datetime(2026, 11, 1, tzinfo=UTC), count=2) == [
        datetime(2028, 2, 29, tzinfo=UTC),
        datetime(2032, 2, 29, tzinfo=UTC),
    ]


async def test_api_answers_422_instead_of_500(client, tokens, fake_github):
    preview = await client.get(
        "/api/v1/schedules/preview", params={"cron": "0 0 31 2 *"}, headers=auth(tokens.viewer)
    )
    assert preview.status_code == 422
    assert "ninguna fecha posible" in preview.json()["detail"]
    body = {"name": "Imposible", "kind": "weekly_activity", "params": {"repositories": [FULL]}}
    created = await client.post(
        "/api/v1/schedules", json={**body, "cron": "0 0 31 2 *"}, headers=auth(tokens.editor)
    )
    assert created.status_code == 422
    assert "ninguna fecha posible" in created.json()["detail"]

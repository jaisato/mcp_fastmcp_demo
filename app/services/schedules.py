"""Programaciones (cron) de informes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import CroniterBadDateError, croniter
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import SecretBox
from app.db.models import Schedule
from app.delivery.channels import describe_channel, encrypt_channels, parse_channels
from app.reports.builders import Limits
from app.reports.models import ReportKind
from app.services.audit import audit
from app.services.errors import NotFoundError, ValidationFailed
from app.services.reports import enforce_limits, normalize_formats, parse_params

MIN_INTERVAL_SECONDS = 15 * 60


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationFailed(f"Zona horaria desconocida: {tz}") from exc


def next_runs(cron: str, tz: str, after: datetime, count: int = 1) -> list[datetime]:
    """Próximas ejecuciones (en UTC) de una expresión cron evaluada en la zona ``tz``."""
    zone = _zone(tz)
    if not croniter.is_valid(cron) or len(cron.split()) != 5:
        raise ValidationFailed(f"Expresión cron no válida (5 campos): {cron!r}")
    itr = croniter(cron, after.astimezone(zone))
    try:
        return [itr.get_next(datetime).astimezone(UTC) for _ in range(count)]
    except CroniterBadDateError as exc:
        # is_valid() solo mira la sintaxis: "0 0 31 2 *" (31 de febrero) la pasa, pero croniter no
        # encuentra ninguna fecha en su ventana de búsqueda (50 años) y lanza CroniterBadDateError,
        # que salía como 500 en el alta, la edición y las vistas previas de la API y del panel.
        raise ValidationFailed(
            f"La expresión cron no coincide con ninguna fecha posible (p. ej. 31 de febrero): {cron!r}"
        ) from exc


def validate_cron(cron: str, tz: str) -> None:
    first, second = next_runs(cron, tz, datetime.now(UTC), count=2)
    if (second - first).total_seconds() < MIN_INTERVAL_SECONDS:
        raise ValidationFailed("La frecuencia mínima de una programación es de 15 minutos")


def _channels(raw: list[dict[str, Any]], box: SecretBox) -> list[dict[str, Any]]:
    try:
        return encrypt_channels(parse_channels(raw), box)
    except ValidationError as exc:
        err = exc.errors(include_url=False)[0]
        where = ".".join(str(p) for p in err.get("loc", ()))
        raise ValidationFailed(f"Canal no válido ({where}): {err['msg']}") from exc


async def list_schedules(session: AsyncSession) -> list[Schedule]:
    result = await session.execute(select(Schedule).order_by(Schedule.name))
    return list(result.scalars())


async def get_schedule(session: AsyncSession, schedule_id: uuid.UUID) -> Schedule:
    schedule = await session.get(Schedule, schedule_id)
    if schedule is None:
        raise NotFoundError("Programación no encontrada")
    return schedule


async def create_schedule(
    session: AsyncSession,
    box: SecretBox,
    *,
    name: str,
    kind: str,
    params: dict[str, Any],
    cron: str,
    timezone: str = "UTC",
    formats: list[str] | None = None,
    channels: list[dict[str, Any]] | None = None,
    enabled: bool = True,
    actor: str,
    limits: Limits | None = None,
) -> Schedule:
    if not name.strip():
        raise ValidationFailed("El nombre es obligatorio")
    validated = parse_params(kind, params)
    if limits is not None:
        enforce_limits(kind, validated, limits)
    validate_cron(cron, timezone)
    schedule = Schedule(
        name=name.strip()[:120],
        kind=ReportKind(kind).value,
        params=validated.model_dump(mode="json"),
        cron=cron.strip(),
        timezone=timezone,
        formats=list(normalize_formats(formats)),
        channels=_channels(channels or [], box),
        enabled=enabled,
        next_run_at=next_runs(cron, timezone, datetime.now(UTC))[0] if enabled else None,
    )
    session.add(schedule)
    await session.flush()
    audit(session, actor=actor, action="schedule.create", entity="schedule", entity_id=schedule.id)
    return schedule


async def update_schedule(
    session: AsyncSession,
    box: SecretBox,
    schedule_id: uuid.UUID,
    *,
    actor: str,
    limits: Limits | None = None,
    **changes: Any,
) -> Schedule:
    schedule = await get_schedule(session, schedule_id)
    if "name" in changes and changes["name"] is not None:
        schedule.name = str(changes["name"]).strip()[:120]
    if changes.get("params") is not None:
        validated = parse_params(schedule.kind, changes["params"])
        if limits is not None:
            enforce_limits(schedule.kind, validated, limits)
        schedule.params = validated.model_dump(mode="json")
    if changes.get("formats") is not None:
        schedule.formats = list(normalize_formats(changes["formats"]))
    if changes.get("channels") is not None:
        schedule.channels = _channels(changes["channels"], box)
    cron = changes.get("cron") or schedule.cron
    tz = changes.get("timezone") or schedule.timezone
    if changes.get("cron") or changes.get("timezone"):
        validate_cron(cron, tz)
        schedule.cron, schedule.timezone = cron, tz
    if changes.get("enabled") is not None:
        schedule.enabled = bool(changes["enabled"])
    schedule.next_run_at = (
        next_runs(schedule.cron, schedule.timezone, datetime.now(UTC))[0] if schedule.enabled else None
    )
    audit(session, actor=actor, action="schedule.update", entity="schedule", entity_id=schedule.id)
    return schedule


async def delete_schedule(session: AsyncSession, schedule_id: uuid.UUID, *, actor: str) -> None:
    schedule = await get_schedule(session, schedule_id)
    await session.delete(schedule)
    audit(session, actor=actor, action="schedule.delete", entity="schedule", entity_id=schedule_id)


def schedule_to_dict(schedule: Schedule, box: SecretBox | None = None) -> dict[str, Any]:
    return {
        "id": str(schedule.id),
        "name": schedule.name,
        "kind": schedule.kind,
        "params": schedule.params,
        "cron": schedule.cron,
        "timezone": schedule.timezone,
        "formats": schedule.formats,
        "channels": [
            {"type": c.get("type"), "description": describe_channel(c, box)} for c in schedule.channels
        ],
        "enabled": schedule.enabled,
        "next_run_at": schedule.next_run_at.isoformat() if schedule.next_run_at else None,
        "last_run_at": schedule.last_run_at.isoformat() if schedule.last_run_at else None,
        "last_run_id": str(schedule.last_run_id) if schedule.last_run_id else None,
    }

"""Orquestación de entregas tras completar una ejecución programada."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from app.context import AppContext
from app.db.models import Delivery, ReportRun, Schedule
from app.delivery.channels import (
    Channel,
    EmailChannel,
    GitHubReleaseChannel,
    decrypt_channel,
    describe_channel,
)
from app.delivery.senders import DeliveryPayload, send
from app.logging_setup import get_logger
from app.services.reports import artifact_download_url, artifact_filename, get_run

log = get_logger(__name__)
_MAX_LINK_TTL = 7 * 24 * 3600  # máximo de SigV4


async def _payload(ctx: AppContext, run: ReportRun, needed_formats: set[str]) -> DeliveryPayload:
    links: dict[str, str] = {}
    attachments: dict[str, tuple[str, bytes, str]] = {}
    for artifact in run.artifacts:
        url = await artifact_download_url(ctx, run, artifact.format, ttl_seconds=_MAX_LINK_TTL)
        if url:
            links[artifact.format] = url
        if artifact.format in needed_formats:
            data = await ctx.storage.get(artifact.object_key)
            ext = artifact.object_key.rsplit(".", 1)[-1]
            attachments[artifact.format] = (artifact_filename(run, artifact.format, ext), data, artifact.mime)
    return DeliveryPayload(
        run_id=str(run.id),
        kind=run.kind,
        title=run.title or run.kind,
        summary=run.summary or "",
        report_url=f"{ctx.settings.public_base_url.rstrip('/')}/reports/{run.id}",
        links=links,
        attachments=attachments,
    )


def _usable_channel(raw: dict[str, Any], ctx: AppContext) -> tuple[Channel | None, str | None]:
    """El canal guardado ya descifrado y validado, o ``None`` y el motivo por el que no se puede usar.

    Un canal que no se descifra (cambió FERNET_KEY/SECRET_KEY) o que ya no valida (guardado antes de
    endurecer la validación) lanzaba al preparar la entrega: no se entregaba por ningún canal de la
    programación, tampoco por los sanos, ni quedaba registro. El motivo solo lleva textos fijos, el campo
    y el tipo de error: la entrada es el secreto ya descifrado (URL o firma), y el mensaje del validador
    también puede llevar trozos de ella aunque se pida sin la entrada (con ``https://[token]/hook``,
    urlsplit dice "'token' does not appear to be an IPv4 or IPv6 address").
    """
    try:
        return decrypt_channel(raw, ctx.secret_box), None
    except ValidationError as exc:
        error = exc.errors(include_url=False, include_input=False, include_context=False)[0]
        where = ".".join(str(part) for part in error.get("loc", ()))
        return None, f"El canal guardado ya no es válido ({where}: {error['type']}); edita la programación"
    except ValueError as exc:  # SecretBox.decrypt: InvalidToken, con un texto fijo
        return None, str(exc)


async def deliver_run(
    ctx: AppContext,
    run_id: uuid.UUID,
    *,
    channels: list[dict[str, Any]] | None = None,
    base_delay: float = 1.0,
) -> list[Delivery]:
    async with ctx.sessionmaker() as session:
        run = await get_run(session, run_id)
        if run.status != "succeeded":
            return []
        if channels is None:
            schedule = await session.get(Schedule, run.schedule_id) if run.schedule_id else None
            channels = list(schedule.channels) if schedule else []
        if not channels:
            return []
        parsed = [(raw, *_usable_channel(raw, ctx)) for raw in channels]
        needed: set[str] = set()
        for _, ch, _ in parsed:
            if isinstance(ch, EmailChannel):
                needed |= set(ch.attach)
            elif isinstance(ch, GitHubReleaseChannel):
                needed |= set(ch.formats)
        payload = await _payload(ctx, run, needed)
        results: list[Delivery] = []
        for raw, channel, problem in parsed:
            delivery = Delivery(
                run_id=run.id,
                channel=(channel.type if channel else str(raw.get("type") or "?"))[:20],
                target=describe_channel(raw, ctx.secret_box)[:300],
            )
            session.add(delivery)
            if channel is None:
                delivery.status = "failed"
                delivery.last_error = problem
                log.warning(
                    "delivery_channel_unusable", run_id=str(run.id), channel=delivery.channel, error=problem
                )
                results.append(delivery)
                continue
            for attempt in range(1, ctx.settings.delivery_max_attempts + 1):
                delivery.attempts = attempt
                try:
                    await send(channel, payload, settings=ctx.settings, gh=ctx.github)
                except Exception as exc:
                    delivery.last_error = str(exc)[:1000]
                    log.warning(
                        "delivery_failed",
                        run_id=str(run.id),
                        channel=channel.type,
                        attempt=attempt,
                        error=str(exc),
                    )
                    if attempt < ctx.settings.delivery_max_attempts:
                        await asyncio.sleep(base_delay * attempt)
                    continue
                delivery.status = "sent"
                delivery.last_error = None
                delivery.delivered_at = datetime.now(UTC)
                break
            else:
                delivery.status = "failed"
            results.append(delivery)
        await session.commit()
        return results

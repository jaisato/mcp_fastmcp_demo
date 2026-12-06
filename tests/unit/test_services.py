"""Casos de uso: informes, reintentos, política de LLM, programaciones, scheduler y entregas."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import structlog
from sqlalchemy import select

from app.auth.security import SYSTEM_PRINCIPAL
from app.db.models import ReportRun, Schedule
from app.jobs import scheduler
from app.services import deliveries, repositories, schedules
from app.services import reports as report_service
from app.services.errors import NotFoundError, ValidationFailed
from tests.support import FULL


async def _create(ctx, **kwargs):
    async with ctx.sessionmaker() as session:
        run, _ = await report_service.create_run(
            ctx, session, principal=SYSTEM_PRINCIPAL, enqueue=False, **kwargs
        )
    return run


async def test_validaciones_al_crear(ctx):
    with pytest.raises(ValidationFailed, match="desconocido"):
        await _create(ctx, kind="otro", params={}, formats=None)
    with pytest.raises(ValidationFailed, match="Formatos"):
        await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["odt"])
    with pytest.raises(ValidationFailed):
        await _create(ctx, kind="repo_health", params={"repository": "nope"}, formats=None)
    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=None)
    assert run.formats == ["pdf", "markdown"]
    assert report_service.repositories_of("weekly_activity", {"repositories": ["a/b"]}) == ["a/b"]
    assert report_service.repositories_of("repo_health", {}) == []


async def test_ejecucion_idempotente_y_errores_transitorios(ctx, fake_github):
    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["markdown"])
    fake_github.fail_with["/octo/demo"] = 502
    with pytest.raises(report_service.TransientReportError):
        await report_service.execute_run(ctx, run.id)
    async with ctx.sessionmaker() as session:
        assert (await report_service.get_run(session, run.id)).status == "queued"
    fake_github.fail_with.clear()
    done = await report_service.execute_with_retries(ctx, run.id, base_delay=0)
    assert done.status == "succeeded"
    assert done.attempts == 2
    again = await report_service.execute_run(ctx, run.id)
    assert again.attempts == 2  # ya terminado: no se repite


async def test_reintentos_agotados(ctx, fake_github):
    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["markdown"])
    fake_github.fail_with["/octo/demo"] = 502
    final = await report_service.execute_with_retries(ctx, run.id, max_attempts=2, base_delay=0)
    assert final.status == "failed"
    assert "502" in final.error


async def test_error_inesperado_se_registra(ctx, fake_github, monkeypatch):
    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["markdown"])

    async def boom(*args, **kwargs):
        raise KeyError("x")

    monkeypatch.setattr(report_service, "generate_report", boom)
    final = await report_service.execute_run(ctx, run.id)
    assert final.status == "failed"
    assert final.error == "Error interno: KeyError"


async def test_fallo_de_bd_a_mitad_no_deja_la_ejecucion_en_running(ctx, fake_github, monkeypatch):
    """Un error de la BD deja la sesión en estado 'rollback pendiente': el fallo debe registrarse igual."""
    from app.db.models import ReportArtifact

    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["markdown"])

    async def broken_store(ctx, session, run, artifacts):
        # Dos artefactos con el mismo (run_id, format): el flush falla por la restricción única.
        for _ in range(2):
            session.add(
                ReportArtifact(
                    run_id=run.id, format="markdown", object_key="k", bytes=0, mime="m", sha256="0"
                )
            )
        await session.flush()

    monkeypatch.setattr(report_service, "_store_artifacts", broken_store)
    final = await report_service.execute_run(ctx, run.id)
    assert final.status == "failed"
    assert final.error.startswith("Error interno:")
    async with ctx.sessionmaker() as session:
        assert (await report_service.get_run(session, run.id)).status == "failed"


async def test_fallo_de_almacenamiento_a_mitad_no_guarda_artefactos_parciales(ctx, fake_github, monkeypatch):
    from app.storage.base import StorageError

    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["markdown", "html"])
    real_put = ctx.storage.put
    calls = []

    async def flaky_put(key, data, content_type):
        calls.append(key)
        if len(calls) == 2:
            raise StorageError("S3 caído")
        await real_put(key, data, content_type)

    monkeypatch.setattr(ctx.storage, "put", flaky_put)
    with pytest.raises(report_service.TransientReportError):
        await report_service.execute_run(ctx, run.id)
    async with ctx.sessionmaker() as session:
        stored = await report_service.get_run(session, run.id)
        assert stored.status == "queued"
        assert stored.artifacts == []
    monkeypatch.setattr(ctx.storage, "put", real_put)
    done = await report_service.execute_run(ctx, run.id)
    assert done.status == "succeeded"
    assert sorted(a.format for a in done.artifacts) == ["html", "markdown"]


async def test_politica_de_llm(ctx, fake_github):
    fake_github.repos["octo/privado"] = {
        **fake_github.repos[FULL],
        "full_name": "octo/privado",
        "private": True,
    }
    async with ctx.sessionmaker() as session:
        assert await repositories.llm_allowed_for(session, ctx.github, [FULL])
        assert not await repositories.llm_allowed_for(session, ctx.github, ["octo/privado"])
        await repositories.create_repository(session, ctx.github, full_name="octo/privado", actor="t")
        assert await repositories.llm_allowed_for(session, ctx.github, ["octo/privado"])
        repo = await repositories.get_by_full_name(session, "octo/privado")
        await repositories.update_repository(session, repo.id, llm_allowed=False, actor="t")
        assert not await repositories.llm_allowed_for(session, ctx.github, ["octo/privado", FULL])
        with pytest.raises(NotFoundError):
            await repositories.update_repository(session, uuid.uuid4(), llm_allowed=True, actor="t")
        with pytest.raises(NotFoundError):
            await repositories.delete_repository(session, uuid.uuid4(), actor="t")


async def test_cotas_del_semanal_antes_de_gastar_cupo_de_github(ctx, fake_github):
    """llm_allowed_for hace un GET por repo no registrado: las cotas tienen que ir antes."""
    repos = [f"octo/repo{n}" for n in range(ctx.settings.report_max_repos + 1)]
    for name in repos:  # repos reales: el código anterior los pedía todos antes de fallar
        fake_github.repos[name] = {**fake_github.repos[FULL], "full_name": name}
    with pytest.raises(ValidationFailed, match="Máximo"):
        await _create(ctx, kind="weekly_activity", params={"repositories": repos}, formats=["markdown"])
    with pytest.raises(ValidationFailed, match="ventana"):
        await _create(
            ctx, kind="weekly_activity", params={"repositories": [FULL], "since": "2000-01-01"}, formats=None
        )
    # Lo que ya estaba en la cola (el scheduler no pasa por create_run) falla sin tocar GitHub.
    async with ctx.sessionmaker() as session:
        queued = ReportRun(
            kind="weekly_activity", params={"repositories": repos}, formats=["markdown"],
            status="queued", requested_by="t",
        )  # fmt: skip
        session.add(queued)
        await session.commit()
    done = await report_service.execute_run(ctx, queued.id)
    assert done.status == "failed"
    assert "Máximo" in (done.error or "")
    assert fake_github.calls == []


async def test_programaciones_respetan_las_cotas(ctx):
    limits = report_service.limits_for(ctx.settings)
    too_many = {"repositories": [f"octo/repo{n}" for n in range(limits.max_repos + 1)]}
    common = {"name": "Semanal", "kind": "weekly_activity", "cron": "0 8 * * 1", "actor": "t"}
    async with ctx.sessionmaker() as session:
        with pytest.raises(ValidationFailed, match="Máximo"):
            await schedules.create_schedule(session, ctx.secret_box, params=too_many, limits=limits, **common)
        schedule = await schedules.create_schedule(
            session, ctx.secret_box, params={"repositories": [FULL]}, limits=limits, **common
        )
        with pytest.raises(ValidationFailed, match="Máximo"):
            await schedules.update_schedule(
                session, ctx.secret_box, schedule.id, actor="t", limits=limits, params=too_many
            )
        assert schedule.params["repositories"] == [FULL]


async def test_politica_de_llm_sin_campo_private_no_permite(ctx, fake_github):
    """Sin un "private": false explícito no se asume que el repo sea público."""
    fake_github.repos["octo/raro"] = {"full_name": "octo/raro", "default_branch": "main"}
    async with ctx.sessionmaker() as session:
        assert not await repositories.llm_allowed_for(session, ctx.github, ["octo/raro"])


async def test_politica_de_llm_de_un_repo_renombrado_usa_tambien_el_nombre_actual(ctx, fake_github):
    """Con el nombre antiguo, get_repo sigue la redirección: la prohibición del nombre actual vale."""
    fake_github.repos["octo/viejo"] = {**fake_github.repos[FULL]}  # público, full_name == "octo/demo"
    async with ctx.sessionmaker() as session:
        await repositories.create_repository(
            session, ctx.github, full_name=FULL, llm_allowed=False, actor="t"
        )
        await session.commit()
        # Nombre antiguo sin registrar: antes bastaba con que GitHub dijera "private": false.
        assert not await repositories.llm_allowed_for(session, ctx.github, ["octo/viejo"])
        # Nombre antiguo registrado con el LLM permitido: la entrada del nombre actual lo prohíbe.
        await repositories.create_repository(
            session, ctx.github, full_name="octo/viejo", actor="t", verify=False
        )
        await session.commit()
        assert not await repositories.llm_allowed_for(session, ctx.github, ["octo/viejo"])
        # Sin prohibición en ninguno de los dos nombres, se permite.
        current = await repositories.get_by_full_name(session, FULL)
        await repositories.update_repository(session, current.id, llm_allowed=True, actor="t")
        assert await repositories.llm_allowed_for(session, ctx.github, ["octo/viejo"])


def test_next_runs_en_zona_horaria():
    after = datetime(2026, 3, 27, 12, 0, tzinfo=UTC)  # antes del cambio de hora en Madrid
    runs = schedules.next_runs("0 8 * * 1", "Europe/Madrid", after, count=2)
    assert runs[0] == datetime(2026, 3, 30, 6, 0, tzinfo=UTC)  # CEST (UTC+2)
    assert runs[1] - runs[0] == timedelta(days=7)
    with pytest.raises(ValidationFailed, match="cron"):
        schedules.next_runs("no es cron", "UTC", after)
    with pytest.raises(ValidationFailed, match="Zona"):
        schedules.next_runs("0 8 * * 1", "Marte/Olympus", after)
    with pytest.raises(ValidationFailed, match="15 minutos"):
        schedules.validate_cron("*/5 * * * *", "UTC")


async def test_programaciones_y_scheduler(ctx, fake_github):
    enqueued: list[uuid.UUID] = []

    async def capture(run_id: uuid.UUID) -> None:
        enqueued.append(run_id)

    ctx.enqueue = capture
    async with ctx.sessionmaker() as session:
        schedule = await schedules.create_schedule(
            session, ctx.secret_box, name="Salud", kind="repo_health", params={"repository": FULL},
            cron="0 * * * *", formats=["markdown"],
            channels=[{"type": "slack", "webhook_url": "https://hooks.slack.com/services/T/B/X"}], actor="t",
        )  # fmt: skip
        schedule.next_run_at = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()
        assert schedule.channels[0]["webhook_url"].startswith("enc:v1:")
        with pytest.raises(ValidationFailed, match="nombre"):
            await schedules.create_schedule(
                session, ctx.secret_box, name=" ", kind="repo_health", params={"repository": FULL},
                cron="0 * * * *", actor="t",
            )  # fmt: skip
        with pytest.raises(ValidationFailed, match="Canal"):
            await schedules.update_schedule(
                session, ctx.secret_box, schedule.id, actor="t", channels=[{"type": "email", "to": []}]
            )

    created = await scheduler.tick(ctx)
    assert created == enqueued and len(created) == 1
    assert await scheduler.tick(ctx) == []  # next_run_at avanzó
    async with ctx.sessionmaker() as session:
        run = (await session.execute(select(ReportRun))).scalar_one()
        assert run.schedule_id == schedule.id
        assert run.requested_by == f"schedule:{schedule.id}"
        refreshed = await session.get(Schedule, schedule.id)
        assert refreshed.last_run_id == run.id and refreshed.next_run_at > datetime.now(UTC).replace(
            tzinfo=None
        )
        updated = await schedules.update_schedule(
            session, ctx.secret_box, schedule.id, actor="t", cron="30 9 * * *", timezone="UTC",
            formats=["pdf"], params={"repository": FULL}, name="Nuevo",
        )  # fmt: skip
        assert updated.cron == "30 9 * * *" and updated.name == "Nuevo"
        assert schedules.schedule_to_dict(updated, ctx.secret_box)["channels"][0]["type"] == "slack"
        await schedules.delete_schedule(session, schedule.id, actor="t")
        await session.commit()
        with pytest.raises(NotFoundError):
            await schedules.get_schedule(session, schedule.id)


async def test_un_cron_guardado_que_ya_no_se_puede_planificar_no_bloquea_el_scheduler(ctx, fake_github):
    """Lanzaba fuera del bucle antes del commit: ninguna programación vencida recibía su ejecución, nunca."""
    enqueued: list[uuid.UUID] = []

    async def capture(run_id: uuid.UUID) -> None:
        enqueued.append(run_id)

    ctx.enqueue = capture
    due = datetime.now(UTC) - timedelta(minutes=1)
    async with ctx.sessionmaker() as session:
        # Guardada sin pasar por validate_cron (p. ej. antes de que el alta la rechazara con 422).
        broken = Schedule(
            name="31 de febrero", kind="repo_health", params={"repository": FULL}, cron="0 0 31 2 *",
            timezone="UTC", formats=["markdown"], channels=[], next_run_at=due,
        )  # fmt: skip
        healthy = Schedule(
            name="Cada hora", kind="repo_health", params={"repository": FULL}, cron="0 * * * *",
            timezone="UTC", formats=["markdown"], channels=[], next_run_at=due,
        )  # fmt: skip
        session.add_all([broken, healthy])
        await session.commit()

    created = await scheduler.tick(ctx)
    assert len(created) == 2 and created == enqueued
    assert await scheduler.tick(ctx) == []  # la rota ya no se reclama en cada tick
    async with ctx.sessionmaker() as session:
        broken_now = await session.get(Schedule, broken.id)
        healthy_now = await session.get(Schedule, healthy.id)
        assert broken_now.next_run_at is None and broken_now.enabled
        assert broken_now.last_run_id in created
        assert healthy_now.next_run_at is not None and healthy_now.last_run_id in created
        assert schedules.schedule_to_dict(broken_now)["next_run_at"] is None
        # Corregir el cron vuelve a planificarla.
        fixed = await schedules.update_schedule(
            session, ctx.secret_box, broken.id, actor="t", cron="0 0 28 2 *"
        )
        assert fixed.next_run_at is not None


async def test_run_forever_se_detiene(ctx):
    ctx.settings.scheduler_interval_seconds = 0.01
    stop = asyncio.Event()
    task = asyncio.create_task(scheduler.run_forever(ctx, stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=2)


async def test_heartbeat(fake_github):
    fake_github.router.get("https://hc.example/ping").respond(200)
    await scheduler._heartbeat("https://hc.example/ping")
    await scheduler._heartbeat(None)


async def test_entregas_con_reintentos(ctx, fake_github):
    calls: list[httpx.Request] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500 if len(calls) == 1 else 200)

    fake_github.router.post("https://hooks.example.test/flaky").mock(side_effect=flaky)
    fake_github.router.post("https://hooks.example.test/down").respond(503)
    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["pdf"])
    await report_service.execute_run(ctx, run.id)
    channels = [
        {"type": "webhook", "url": "https://hooks.example.test/flaky"},
        {"type": "webhook", "url": "https://hooks.example.test/down"},
        {"type": "email", "to": ["a@example.com"]},
    ]
    results = await deliveries.deliver_run(ctx, run.id, channels=channels, base_delay=0)
    statuses = [(d.channel, d.status, d.attempts) for d in results]
    assert statuses == [("webhook", "sent", 2), ("webhook", "failed", 3), ("email", "failed", 3)]
    assert "SMTP" in results[2].last_error
    assert await deliveries.deliver_run(ctx, run.id, channels=[]) == []


async def test_un_canal_inservible_no_impide_entregar_por_los_demas(ctx, fake_github):
    """Un canal que no se descifra o que ya no valida lanzaba antes de entregar nada y sin dejar registro."""
    fake_github.router.post("https://hooks.example.test/ok").respond(200)
    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["pdf"])
    await report_service.execute_run(ctx, run.id)
    leaked = "https://hooks.example.test/secreto-que-no-debe-salir"
    channels = [
        {"type": "webhook", "url": "enc:v1:no-se-puede-descifrar"},  # cambió FERNET_KEY/SECRET_KEY
        {"type": "webhook", "url": ctx.secret_box.encrypt(leaked.replace("https", "ftp"))},  # ya no valida
        {"type": "teams", "url": "https://example.test"},  # tipo que ya no existe
        {"type": "webhook", "url": ctx.secret_box.encrypt("https://hooks.example.test/ok")},
    ]
    results = await deliveries.deliver_run(ctx, run.id, channels=channels, base_delay=0)
    statuses = [(d.channel, d.status, d.attempts) for d in results]
    assert statuses == [("webhook", "failed", 0), ("webhook", "failed", 0), ("teams", "failed", 0),
                        ("webhook", "sent", 1)]  # fmt: skip
    assert "descifrar" in results[0].last_error
    assert "url" in results[1].last_error and "secreto" not in results[1].last_error
    assert "secreto" not in results[1].target
    assert results[2].last_error
    async with ctx.sessionmaker() as session:
        stored = await report_service.get_run(session, run.id)
        assert [d.status for d in stored.deliveries] == ["failed", "failed", "failed", "sent"]


async def test_un_canal_con_la_url_mal_formada_no_filtra_el_secreto(ctx, fake_github):
    """El mensaje de un validador puede llevar trozos del secreto aunque se pida sin la entrada: con
    ``https://[secret-token]/hook``, urlsplit dice "'secret-token' does not appear to be an IPv4...".
    Ni ``last_error`` (lo que muestra el detalle del informe) ni el log pueden copiarlo, y describir el
    webhook para la entrega no puede lanzar con él."""
    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["pdf"])
    await report_service.execute_run(ctx, run.id)
    malformed = ctx.secret_box.encrypt("https://[secret-token]/hook")
    channels = [{"type": "slack", "webhook_url": malformed}, {"type": "webhook", "url": malformed}]
    with structlog.testing.capture_logs() as logs:
        results = await deliveries.deliver_run(ctx, run.id, channels=channels, base_delay=0)
    assert [(d.channel, d.status) for d in results] == [("slack", "failed"), ("webhook", "failed")]
    assert [d.attempts for d in results] == [0, 0]
    assert all("url" in d.last_error and "value_error" in d.last_error for d in results)
    assert [e["event"] for e in logs].count("delivery_channel_unusable") == 2
    async with ctx.sessionmaker() as session:
        stored = (await report_service.get_run(session, run.id)).deliveries
    shown = repr([(d.target, d.last_error) for d in stored]) + repr(logs)
    assert "secret-token" not in shown


async def test_entregas_de_run_no_terminado(ctx):
    run = await _create(ctx, kind="repo_health", params={"repository": FULL}, formats=["pdf"])
    assert await deliveries.deliver_run(ctx, run.id) == []


async def test_alta_de_un_nombre_antiguo_de_un_repo_ya_registrado_es_conflicto(ctx, fake_github):
    """GitHub devuelve el nombre canónico (redirección de un repo renombrado): era un IntegrityError (500)."""
    from app.services.errors import ConflictError

    fake_github.repos["octo/viejo"] = {**fake_github.repos[FULL]}  # full_name == "octo/demo"
    async with ctx.sessionmaker() as session:
        await repositories.create_repository(session, ctx.github, full_name=FULL, actor="t")
        await session.commit()
        with pytest.raises(ConflictError, match="ya está registrado"):
            await repositories.create_repository(session, ctx.github, full_name="octo/viejo", actor="t")


async def test_alta_simultanea_del_mismo_repo_es_conflicto(ctx, monkeypatch):
    """Si otra petición inserta el repo entre la comprobación y el flush: 409, no IntegrityError."""
    from app.services.errors import ConflictError

    async def nunca_registrado(session, full_name):
        return None

    async with ctx.sessionmaker() as session:
        await repositories.create_repository(session, ctx.github, full_name=FULL, actor="t", verify=False)
        await session.commit()
        monkeypatch.setattr(repositories, "get_by_full_name", nunca_registrado)
        with pytest.raises(ConflictError, match="ya está registrado"):
            await repositories.create_repository(session, ctx.github, full_name=FULL, actor="t", verify=False)

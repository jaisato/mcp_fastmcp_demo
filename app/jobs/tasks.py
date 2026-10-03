from __future__ import annotations

import uuid

from app.context import get_context
from app.jobs.broker import broker
from app.logging_setup import get_logger
from app.services.deliveries import deliver_run
from app.services.reports import execute_with_retries

log = get_logger(__name__)


@broker.task(task_name="repopulse.generate_report")
async def generate_report_task(run_id: str) -> str:
    ctx = get_context()
    run = await execute_with_retries(ctx, uuid.UUID(run_id))
    if run.status == "succeeded" and run.schedule_id is not None:
        try:
            await deliver_run(ctx, run.id)
        except Exception:
            log.exception("delivery_crashed", run_id=run_id)
    return run.status

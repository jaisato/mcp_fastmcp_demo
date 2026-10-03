# ADR 0003: Taskiq sobre Redis y scheduler propio con cron en Postgres

- Estado: aceptada
- Fecha: 2026-09-27

## Contexto

Los informes tardan segundos (GitHub + LLM + PDF) y deben ejecutarse fuera de la petición. Las programaciones las crea el usuario (dinámicas, con zona horaria).

## Decisión

Cola Taskiq (`ListQueueBroker`, async, broker en memoria en tests). Scheduler propio: cada 30 s toma las programaciones vencidas con `FOR UPDATE SKIP LOCKED`, crea `report_runs` idempotentes y encola. Una sola instancia es líder gracias a `pg_try_advisory_lock`.

## Consecuencias

El estado vive en Postgres (auditable), no en la cola. taskiq 0.13 rompió taskiq-redis, así que se fija `taskiq<0.13` hasta que se publique una versión compatible (Dependabot + CI lo detectarán).

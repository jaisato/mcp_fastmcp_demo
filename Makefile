# RepoPulse — tareas de desarrollo (WSL2 Ubuntu + Docker).
SHELL := /bin/bash
export LOCAL_UID := $(shell id -u)
export LOCAL_GID := $(shell id -g)

COMPOSE := docker compose
RUN := $(COMPOSE) run --rm --no-deps api
PYTEST_UNIT := pytest -m "not integration and not e2e and not live"

.DEFAULT_GOAL := help
.PHONY: help bootstrap build up down clean restart logs ps shell migrate makemigration seed \
        fmt lint typecheck test test-unit test-integration test-e2e cov check mcp-stdio mcp-inspector \
        openapi image lf

help: ## Muestra esta ayuda
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

bootstrap: ## Primera puesta en marcha: .env, build, migraciones y seed
	@test -f .env || (printf '# Secretos locales (no versionado). Ver .env.example\nGITHUB_TOKEN=\n' > .env && echo "Creado .env")
	@mkdir -p data
	$(COMPOSE) build
	$(COMPOSE) up -d postgres redis s3 mailpit
	$(COMPOSE) run --rm migrate
	$(COMPOSE) run --rm --no-deps api python -m app.cli seed-dev
	@echo "Listo: 'make up' y abre http://localhost:8080 (docs en /docs, MCP en /mcp)"

build: ## Construye la imagen de desarrollo
	$(COMPOSE) build

up: ## Levanta todo el stack en segundo plano
	@mkdir -p data
	$(COMPOSE) up -d
	@echo "API/panel: http://localhost:8080 · Swagger: /docs · MCP: /mcp · Mailpit: http://localhost:8025 · RustFS: http://localhost:9001"

down: ## Para el stack (conserva datos)
	$(COMPOSE) down

clean: ## Para el stack y BORRA volúmenes (Postgres, S3)
	$(COMPOSE) --profile e2e down -v --remove-orphans

restart: ## Reinicia api, worker y scheduler
	$(COMPOSE) restart api worker scheduler

logs: ## Logs de api, worker y scheduler
	$(COMPOSE) logs -f api worker scheduler

ps: ## Estado de los servicios
	$(COMPOSE) ps

shell: ## Shell dentro del contenedor de la app
	$(COMPOSE) run --rm api bash

migrate: ## Aplica migraciones
	$(COMPOSE) run --rm migrate

makemigration: ## Genera una migración: make makemigration m="descripción"
	$(COMPOSE) run --rm api alembic revision --autogenerate -m "$(m)"

seed: ## Crea el admin de desarrollo y una API key
	$(COMPOSE) run --rm api python -m app.cli seed-dev

fmt: ## Formatea el código (ruff)
	$(RUN) sh -c "ruff format . && ruff check --fix ."

lint: ## Lint (ruff) sin modificar
	$(RUN) sh -c "ruff check . && ruff format --check ."

typecheck: ## mypy
	$(RUN) mypy app

test: test-unit ## Alias de test-unit

test-unit: ## Tests unitarios y de API (sin servicios externos)
	$(RUN) $(PYTEST_UNIT) -q

cov: ## Tests unitarios con cobertura (umbral en pyproject)
	$(RUN) $(PYTEST_UNIT) --cov --cov-report=term-missing --cov-report=xml

test-integration: ## Tests contra Postgres/Redis/S3 reales del compose (BD <db>_it y Redis db 1)
	$(COMPOSE) up -d --wait postgres redis s3
	$(COMPOSE) run --rm --no-deps \
		-e TEST_DATABASE_URL=postgresql+asyncpg://repopulse:repopulse@postgres:5432/repopulse \
		-e TEST_REDIS_URL=redis://redis:6379/1 \
		-e TEST_S3_ENDPOINT_URL=http://s3:9000 \
		-e TEST_S3_BUCKET=repopulse-it \
		api pytest -m integration -q

test-e2e: ## Stack completo + GitHub simulado + smoke end-to-end
	GITHUB_API_URL=http://github-stub:8081 LLM_PROVIDER=fake $(COMPOSE) --profile e2e up -d --wait
	$(COMPOSE) run --rm -e E2E_BASE_URL=http://api:8080 -e E2E_STUB_URL=http://github-stub:8081 api pytest -m e2e -q
	@echo "Vuelve a 'make up' para usar GitHub real"

check: lint typecheck cov ## Lo mismo que el CI (lint + tipos + tests con cobertura)

mcp-stdio: ## Servidor MCP compuesto por stdio (para hosts MCP locales)
	@$(COMPOSE) run --rm -T api python -m app.mcp_servers.composed

mcp-inspector: ## Abre MCP Inspector (requiere Node en WSL) contra http://localhost:8080/mcp
	npx -y @modelcontextprotocol/inspector

openapi: ## Exporta el esquema OpenAPI a docs/openapi.json
	curl -fsS http://localhost:8080/openapi.json | python3 -m json.tool > docs/openapi.json

image: ## Construye la imagen de producción local (target runtime)
	docker build --target runtime -t repopulse:local .

lf: ## Normaliza finales de línea a LF (si editas desde Windows)
	git ls-files -z | xargs -0 sed -i 's/\r$$//'

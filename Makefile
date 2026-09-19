.PHONY: build up down logs test shell
build:
	docker compose build
up:
	docker compose up -d
logs:
	docker compose logs -f api
down:
	docker compose down -v
test:
	docker compose run --rm api pytest -q
shell:
	docker compose run --rm api bash

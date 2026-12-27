.PHONY: install test lint sandbox-image up down logs doctor
install: ; uv sync
test: ; uv run pytest -q
lint: ; uv run ruff check src tests
sandbox-image: ; docker build -t dark-factory-sandbox:latest sandbox
up: sandbox-image ; docker compose up -d --build
down: ; docker compose down
logs: ; docker compose logs -f factory
doctor: ; uv run factory doctor

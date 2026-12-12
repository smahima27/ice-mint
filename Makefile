.PHONY: up down test chaos logs

up:
	docker compose up -d --build
	@./scripts/wait_healthy.sh 30 >/dev/null

down:
	docker compose down

test:
	python3 -m unittest -v
	./scripts/smoke_test.sh

chaos:
	./scripts/smoke_test.sh --recovery-only

logs:
	docker compose logs -f ice-mint

.PHONY: up down logs test backup ps update
up:        ## build and start everything
	docker compose up -d --build
down:      ## stop (data is kept)
	docker compose down
logs:      ## follow app + runner logs
	docker compose logs -f app runner
ps:
	docker compose ps
test:      ## run the test suite in the app image
	docker compose build app
	docker run --rm -v "$$PWD:/src" -w /src -e PYTHONPATH=/src printstudio-app:latest \
	  sh -c "pip install -q --user -r requirements-dev.txt && python -m pytest -q tests"
backup:    ## database + order files -> ./backups/
	./scripts/backup.sh
update:    ## pull the latest version and restart (migrations run automatically)
	git pull && docker compose up -d --build

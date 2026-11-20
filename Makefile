.PHONY: install run test clean

install:
	python3 -m venv .venv
	.venv/bin/pip install -r requirements.txt

run:
	.venv/bin/python -m lighter_bot.run

test:
	.venv/bin/python -m pytest -q

clean:
	rm -f data/bot.db data/bot.db-shm data/bot.db-wal

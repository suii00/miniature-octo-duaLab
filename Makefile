PYTHON ?= python3
PORT ?= 8000

.PHONY: run test

run:
	$(PYTHON) dualab.py serve --port $(PORT)

test:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -m unittest discover -s tests

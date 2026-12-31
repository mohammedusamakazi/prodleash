# Every command a contributor or CI needs.
PY_DIRS = prodleash evals tests

.PHONY: help install lint typecheck test evals results lock

help:       ## List the commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'
install:    ## Install the pinned dependencies
	pip install -r requirements-dev.txt
lint:       ## Ruff
	ruff check $(PY_DIRS) && ruff format --check $(PY_DIRS)
typecheck:  ## mypy
	mypy
test:       ## Unit tests
	pytest --cov=prodleash --cov=evals --cov-report=term-missing
evals:      ## Score the baselines and check that docs/results.md is current
	python -m evals.run --check
results:    ## Score the baselines and rewrite docs/results.md
	python -m evals.run --write
lock:       ## Record deliberate label changes (explain each one in the commit)
	python -m evals.lock --write

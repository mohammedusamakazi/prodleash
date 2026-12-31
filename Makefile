# Every command a contributor or CI needs.
PY_DIRS = prodleash evals examples tests deploy demo

.PHONY: help demo install lint typecheck test evals results lock

help:       ## List the commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'
demo:       ## Decide on three example changes, then check the audit log (nothing is executed)
	@for f in rename-database service-selector rerun-tests; do \
	  echo "== $$f"; python -m prodleash decide examples/$$f.json || exit 1; done
	@python -m prodleash verify
install:    ## Install the pinned dependencies
	pip install -r requirements-dev.txt
lint:       ## Ruff
	ruff check $(PY_DIRS) && ruff format --check $(PY_DIRS)
typecheck:  ## mypy
	mypy
test:       ## Unit tests
	pytest --cov=prodleash --cov=evals --cov-report=term-missing
evals:      ## Score the baselines and release gates, and check that docs/results.md is current
	python -m evals.run --check
results:    ## Score the baselines and rewrite docs/results.md
	python -m evals.run --write
lock:       ## Record deliberate label changes (explain each one in the commit)
	python -m evals.lock --write

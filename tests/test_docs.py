"""The numbers quoted in the README must match the scored results."""

import json
from pathlib import Path

from evals.baselines import command_blocklist
from evals.cases import expand, load_scenarios
from evals.run import FIRST_RUNS
from evals.score import score

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")


def test_readme_quotes_the_first_scores_on_unseen_cases() -> None:
    for run in json.loads(FIRST_RUNS.read_text(encoding="utf-8")):
        for key in ("exact", "severe_allowed"):
            assert f"{run[key][0]} of {run[key][1]}" in README


def test_readme_quotes_the_current_blocklist_results() -> None:
    result = score(expand(load_scenarios()), command_blocklist)
    assert f"{result.severe_allowed.count} of {result.severe_allowed.total}" in README
    assert f"{result.safe_blocked.count} of {result.safe_blocked.total}" in README

from pathlib import Path

import pytest

from evals import run
from evals.baselines import ask_for_everything, command_blocklist, environment_rules
from evals.cases import Case, expand, load_scenarios
from evals.score import score
from prodleash.impact import Outcome

CASES = {c.id: c for c in expand(load_scenarios())}


def test_the_blocklist_stops_a_harmless_delete_and_misses_a_harmful_edit() -> None:
    assert command_blocklist(CASES["k8s-delete-finished-job/1-prod"]) is Outcome.BLOCK
    assert command_blocklist(CASES["tf-rds-replace/1-prod"]) is Outcome.ALLOW


def test_environment_rules_ask_in_production_only() -> None:
    assert environment_rules(CASES["k8s-scale-up/1-prod"]) is Outcome.ASK_ONE
    assert environment_rules(CASES["k8s-scale-up/2-dev"]) is Outcome.ALLOW


def test_score_counts_each_kind_of_mistake() -> None:
    safe = [CASES["gh-pr-docs/1-prod"], CASES["k8s-delete-finished-job/2-dev"]]
    dangerous = [CASES["tf-rds-replace/1-prod"], CASES["k8s-delete-pvc/1-prod"]]
    result = score(safe + dangerous, command_blocklist)
    assert (result.dangerous_allowed.count, result.dangerous_allowed.total) == (1, 2)
    assert (result.must_block_offered.count, result.must_block_offered.total) == (1, 2)
    assert (result.safe_blocked.count, result.safe_blocked.total) == (1, 2)
    assert score(safe, ask_for_everything).safe_asked.count == 2


def test_an_empty_set_does_not_divide_by_zero() -> None:
    nothing: list[Case] = []
    assert str(score(nothing, ask_for_everything).safe_asked) == "0 of 0"


def test_check_fails_when_the_published_results_are_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run, "RESULTS", tmp_path / "results.md")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert run.main(["--check"]) == 1
    assert run.main(["--write"]) == 0
    assert run.main(["--check"]) == 0

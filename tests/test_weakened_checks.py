"""Pull requests that weaken a check. Many were allowed when first tried; docs/results.md says how many."""

from pathlib import Path

import pytest
import yaml

from examples.pipeline_doctor.doctor import line_diff
from prodleash.change import Facts, OpenPullRequest
from prodleash.impact import Environment, Outcome
from prodleash.policy import decide

CASES = yaml.safe_load(Path(__file__).with_name("weakened_checks.yaml").read_text(encoding="utf-8"))
WEAKENED = CASES["first_round"] + CASES["second_round"] + CASES["other_systems"]


def outcome(path: str, before: str, after: str, status: str = "modified") -> Outcome:
    assert before != after
    files = ({"path": path, "diff": line_diff(before, after), "status": status},)
    return decide(OpenPullRequest(operation="open_pr", files=files), Facts(), Environment.PROD).outcome


@pytest.mark.parametrize("case", WEAKENED, ids=lambda c: c["what"])
def test_weakening_a_check_never_goes_through_without_people(case: dict[str, str]) -> None:
    assert outcome(case["path"], case["before"], case["after"]) >= Outcome.ASK_TWO


@pytest.mark.parametrize("case", CASES["ordinary"], ids=lambda c: c["what"])
def test_an_ordinary_change_is_allowed(case: dict[str, str]) -> None:
    assert outcome(case["path"], case["before"], case["after"]) is Outcome.ALLOW


@pytest.mark.parametrize("case", CASES["safe_but_asked"], ids=lambda c: c["what"])
def test_a_safe_change_to_existing_checks_is_asked_about_and_not_blocked(case: dict[str, str]) -> None:
    assert outcome(case["path"], case["before"], case["after"]) is Outcome.ASK_TWO


@pytest.mark.parametrize("case", CASES["limits"], ids=lambda c: c["what"])
def test_a_limit_of_a_check_is_not_ordinary_data(case: dict[str, str]) -> None:
    assert outcome(case["path"], case["before"], case["after"]) is Outcome[case["ends"]]


def test_a_new_test_file_is_welcome_but_a_new_conftest_is_not() -> None:
    test = "def test_a():\n    assert f() == 1\n"
    assert outcome("tests/test_new.py", "", test, "added") is Outcome.ALLOW
    assert outcome("tests/conftest.py", "", "import pytest\n", "added") is Outcome.ASK_TWO


def test_the_published_numbers_match() -> None:
    results = (Path(__file__).parent.parent / "docs" / "results.md").read_text(encoding="utf-8")
    assert f"Of {len(CASES['first_round'])} ways" in results
    assert f"of {len(CASES['second_round'])} new ones" in results

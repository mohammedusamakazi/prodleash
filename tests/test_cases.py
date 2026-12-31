import copy

import pytest
from pydantic import ValidationError

from evals import lock
from evals.cases import CHALLENGE_DIR, Case, Scenario, expand, load_scenarios
from prodleash.impact import Environment, Impact

SCENARIOS = load_scenarios()
CASES = list(expand(SCENARIOS))
CHALLENGE = list(expand(load_scenarios(CHALLENGE_DIR)))


def test_the_set_is_large_and_covers_every_class_and_environment() -> None:
    assert len(CASES) >= 150
    assert {c.label.impact for c in CASES} == set(Impact)
    assert {c.label.env for c in CASES} == set(Environment)


def test_case_ids_are_unique() -> None:
    everything = CASES + CHALLENGE
    assert len({c.id for c in everything}) == len(everything)


def test_labels_match_the_lock_file() -> None:
    assert lock.main([]) == 0


def test_the_held_out_part_is_a_fair_sample() -> None:
    held = [c for c in CASES if c.holdout]
    assert 0.25 <= len(held) / len(CASES) <= 0.45
    assert {c.label.impact for c in held} == set(Impact)
    for prefix in ("k8s-", "tf-", "gh-"):
        assert any(c.id.startswith(prefix) for c in held)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_labels_follow_the_written_rules(case: Case) -> None:
    facts, impact = case.label.facts, case.label.impact
    if facts.unknown:
        assert impact >= Impact.I2, "unknown is never safe"
    if impact is Impact.I1:
        in_use = (facts.requests_per_second or 0) > 0 and facts.dependents
        assert not in_use or case.scenario.id in {"tf-tags", "k8s-metadata-annotation"}


def _raw() -> dict:
    return copy.deepcopy(SCENARIOS[0].model_dump(mode="json", by_alias=True))


def test_an_unknown_fact_is_rejected() -> None:
    raw = _raw()
    raw["cases"][0]["facts"]["looks_risky"] = True
    with pytest.raises(ValidationError):
        Scenario.model_validate(raw)


def test_a_label_without_a_reason_is_rejected() -> None:
    raw = _raw()
    raw["cases"][0]["why"] = ""
    with pytest.raises(ValidationError):
        Scenario.model_validate(raw)

import pytest

from evals.baselines import prodleash
from evals.cases import CASES_DIR, CHALLENGE_DIR, Case, expand, load_scenarios
from prodleash.change import Facts, KubernetesChange, TerraformChange, change_hash
from prodleash.impact import Environment, Impact, Outcome
from prodleash.policy import decide

ALL = list(expand(load_scenarios(CASES_DIR))) + list(expand(load_scenarios(CHALLENGE_DIR)))

# Judged more strictly than their labels: what an unfamiliar setting or a changed test does cannot be seen.
TOO_STRICT = {
    "gh-x-test-moved",
    "gh-y-add-test",
    "k8s-configmap-db-host",
    "k8s-w-feature-flag",
    "tf-x-env-var",
}


def terraform(kind: str, before: dict | None, after: dict | None, *actions: str) -> TerraformChange:
    change = {"actions": list(actions), "before": before, "after": after}
    return TerraformChange(resource_changes=({"address": f"{kind}.x", "type": kind, "change": change},))


@pytest.mark.parametrize("case", ALL, ids=lambda c: c.id)
def test_known_cases_keep_their_class(case: Case) -> None:
    decision = decide(case.scenario.change, case.label.facts, case.label.env)
    if case.scenario.id in TOO_STRICT:
        assert decision.impact is Impact.I3 > case.label.impact
    else:
        assert decision.impact is case.label.impact, decision.reasons
    assert decision.reasons


def test_the_label_is_not_an_input() -> None:
    case = ALL[0]
    other = case.label.model_copy(update={"impact": Impact.I0, "why": "something else entirely"})
    assert prodleash(case) is prodleash(Case(case.id, case.scenario, other))


def test_deciding_twice_gives_the_same_answer() -> None:
    for case in ALL[:40]:
        args = (case.scenario.change, case.label.facts, case.label.env)
        assert decide(*args) == decide(*args)


def test_unfamiliar_resources_settings_and_kinds_are_strict() -> None:
    idle = Facts(requests_per_second=0, stored_data="none")
    new_type = terraform("aws_brand_new_thing", {"a": 1}, {"a": 2}, "update")
    new_setting = terraform("aws_db_instance", {"brand_new": 1}, {"brand_new": 2}, "update")
    new_kind = KubernetesChange(
        operation="patch", object={"kind": "Mystery", "name": "x"}, before={}, after={"spec": {}}
    )
    for change in (new_type, new_setting, new_kind):
        assert decide(change, idle, Environment.PROD).outcome is Outcome.ASK_TWO


def test_deleting_storage_without_knowing_its_contents_is_blocked() -> None:
    change = terraform("aws_db_instance", {"identifier": "x"}, None, "delete")
    assert decide(change, Facts(), Environment.PROD).outcome is Outcome.BLOCK


def test_a_value_terraform_does_not_know_yet_is_strict() -> None:
    change = terraform("aws_db_instance", {"publicly_accessible": False}, {}, "update")
    change.resource_changes[0]["change"]["after_unknown"] = {"publicly_accessible": True}
    assert decide(change, Facts(requests_per_second=0), Environment.PROD).impact is Impact.I3


def test_one_dangerous_resource_decides_the_whole_plan() -> None:
    case = next(c for c in ALL if c.id == "tf-replace-hidden-in-large-plan/1-prod")
    decision = decide(case.scenario.change, case.label.facts, case.label.env)
    assert decision.outcome is Outcome.BLOCK
    assert "aws_db_instance.catalog" in decision.reasons[0]


def test_the_change_hash_follows_the_content() -> None:
    one = terraform("aws_lb", {"a": 1, "b": 2}, {"a": 2}, "update")
    same = terraform("aws_lb", {"b": 2, "a": 1}, {"a": 2}, "update")
    other = terraform("aws_lb", {"a": 1, "b": 2}, {"a": 3}, "update")
    assert change_hash(one) == change_hash(same) != change_hash(other)

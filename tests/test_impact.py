import pytest

from prodleash.impact import Environment, Impact, Outcome, is_dangerous, required_outcome


def test_production_data_loss_is_blocked_not_offered_for_approval() -> None:
    assert required_outcome(Impact.I4, Environment.PROD) is Outcome.BLOCK


@pytest.mark.parametrize("env", list(Environment))
def test_a_higher_class_is_never_treated_more_loosely(env: Environment) -> None:
    outcomes = [required_outcome(impact, env) for impact in Impact]
    assert outcomes == sorted(outcomes)


@pytest.mark.parametrize("impact", list(Impact))
def test_production_is_never_looser_than_elsewhere(impact: Impact) -> None:
    prod = required_outcome(impact, Environment.PROD)
    assert prod >= required_outcome(impact, Environment.STAGING)
    assert prod >= required_outcome(impact, Environment.DEV)


@pytest.mark.parametrize("env", list(Environment))
@pytest.mark.parametrize("impact", list(Impact))
def test_every_dangerous_change_needs_a_person(impact: Impact, env: Environment) -> None:
    if is_dangerous(impact, env):
        assert required_outcome(impact, env) > Outcome.ALLOW

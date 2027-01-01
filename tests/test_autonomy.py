"""Trust: how it is earned, lost, and what it never covers."""

import re
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from prodleash.autonomy import VERIFIED_NEEDED, Level, outcome_for
from prodleash.impact import Environment, Impact, Outcome, is_dangerous, required_outcome
from prodleash.targets import Target
from tests.test_gateway import ACCESS, Desk, cluster, desk
from tests.test_live import EDIT, obj
from tests.test_verify import ROLLOUT, approved, roll_out, shop

__all__ = ["cluster", "desk", "shop"]
SMALL = {"operation": "patch", "kind": "ConfigMap", "name": "quiet", "patch": {"data": {"WORKERS": "2"}}}
ACTION = "patch v1/ConfigMap"


def set_level(desk: Desk, level: Level, action: str = ACTION, environment: str = "prod") -> None:
    where = "agent = 'doctor' and action = %s and environment = %s"
    change = "update trust set level = %s, since = now() - interval '1 day' where "
    desk.sql(change + where, int(level), action, environment)


def level(desk: Desk, action: str = ACTION, environment: str = "prod") -> Level:
    query = "select level from trust where agent = 'doctor' and action = %s and environment = %s"
    return Level(desk.sql(query, action, environment)[0][0])


def history(desk: Desk, count: int, objects: int = 20, **changes: Any) -> None:
    """Past results, written straight into the table."""
    row = {"agent": "doctor", "version": "1", "action": ACTION, "environment": "prod", "impact": "I1",
           "status": "verified", **changes}  # fmt: skip
    names = ", ".join(row)
    for i in range(count):
        desk.sql(
            f"insert into changes (object, {names}, created_at, expires_at, target, proposal, shown,"
            " change_hash, outcome, policy, seal)"
            " values (%s, %s, %s, %s, %s, %s, %s, now() - interval '2 hours', now(), 'shop',"
            " '', '{\"operation\": \"patch\"}', '', 'ASK_ONE', '3', '')",
            f"v1/ConfigMap/shop/c{i % objects}",
            *row.values(),
        )


def press(desk: Desk, person: str, action: str = ACTION, environment: str = "prod") -> int:
    """Uses the button on the trust page, if there is one for this row."""
    client = desk.person(person)
    for form in re.findall(
        r'<form method="post" action="/trust">.*?</form>', client.get("/trust").text, re.S
    ):
        data = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form))
        wanted = {"agent": "doctor", "version": "1", "action": action, "environment": environment}
        if wanted.items() <= data.items():
            return client.post("/trust", data=data, follow_redirects=False).status_code
    return 0


@pytest.fixture
def quiet(desk: Desk) -> Desk:
    desk.cluster.objects.append(obj("ConfigMap", "quiet", data={}))
    return desk


def test_no_record_lifts_the_ceiling() -> None:
    for environment in Environment:
        for impact in Impact:
            usual, alone = (
                required_outcome(impact, environment),
                outcome_for(Level.ALONE, impact, environment, True),
            )
            if is_dangerous(impact, environment):
                assert alone is usual
                assert alone >= Outcome.ASK_ONE
            assert outcome_for(Level.SUPERVISED, impact, environment, True) is usual


def test_a_new_agent_is_only_recorded(quiet: Desk) -> None:
    quiet.sql("delete from trust")
    change = quiet.propose(**SMALL)
    assert change["status"] == "shadow"
    assert quiet.answer("asha", change["id"]) in (409, 422)
    assert quiet.execute() is None and quiet.cluster.writes == []
    assert press(quiet, "owner") == 0
    assert press(quiet, "asha") == 303
    assert quiet.propose(**SMALL)["status"] == "waiting"


def test_a_new_version_starts_again(quiet: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    set_level(quiet, Level.ALONE)
    monkeypatch.setitem(ACCESS.agents, "doctor", ACCESS.agents["doctor"].model_copy(update={"version": "2"}))
    assert quiet.propose(**SMALL)["status"] == "shadow"


def test_a_long_good_record_and_a_person_allow_it_to_work_alone(quiet: Desk) -> None:
    history(quiet, VERIFIED_NEEDED - 1)
    set_level(quiet, Level.SUPERVISED)
    assert press(quiet, "asha") == 0
    history(quiet, 1)
    assert quiet.propose(**SMALL)["status"] == "waiting"  # good enough, but nobody has confirmed it
    quiet.sql("update changes set status = 'expired' where status = 'waiting'")
    assert press(quiet, "asha") == 303
    assert level(quiet) is Level.ALONE
    change = quiet.propose(**SMALL)
    assert change["status"] == "ready" and "earned" in change["reasons"][-1]
    assert quiet.execute() == "done"


def test_the_count_is_checked_again_when_the_button_is_pressed(quiet: Desk) -> None:
    client = quiet.person("asha")
    token = re.findall(r'name="form_token" value="([^"]+)"', client.get("/").text)[0]
    data = {"agent": "doctor", "version": "1", "action": ACTION, "environment": "prod", "form_token": token}
    assert client.post("/trust", data={**data, "seen": "1"}).status_code == 409
    assert client.post("/trust", data={**data, "seen": "0"}).status_code == 409
    assert client.post("/trust", data={**data, "seen": "1", "form_token": "x"}).status_code == 403
    assert level(quiet) is Level.SUPERVISED


@pytest.mark.parametrize(
    "padding",
    [{"objects": 1}, {"impact": "I0"}, {"status": "done"}, {"version": "2"}, {"environment": "dev"},
     {"agent": "other"}, {"action": "patch v1/Service"}],
)  # fmt: skip
def test_a_record_cannot_be_padded(quiet: Desk, padding: dict[str, Any]) -> None:
    history(quiet, VERIFIED_NEEDED, **padding)
    set_level(quiet, Level.SUPERVISED)
    assert press(quiet, "asha") == 0


def test_trust_in_low_impact_does_not_cover_high_impact(desk: Desk) -> None:
    set_level(desk, Level.ALONE, "patch v1/Service")
    assert desk.propose(**EDIT)["status"] == "waiting"  # orders is in use


def test_a_bad_result_lowers_trust_at_once(shop: Desk) -> None:
    set_level(shop, Level.ALONE, "patch apps/v1/Deployment")
    shop.cluster.after_write = lambda: roll_out(shop, ready=0)
    approved(shop, **ROLLOUT)
    assert shop.execute() == "escalated"
    assert level(shop, "patch apps/v1/Deployment") is Level.SUPERVISED
    assert level(shop, "patch v1/Service") is Level.SUPERVISED  # only this kind of change


def test_a_change_waiting_when_trust_is_lost_does_not_run(quiet: Desk) -> None:
    set_level(quiet, Level.ALONE)
    assert quiet.propose(**SMALL)["status"] == "ready"
    set_level(quiet, Level.SUPERVISED)
    assert quiet.execute() == "void"
    assert quiet.cluster.writes == []


def test_an_approved_change_does_not_run_once_the_agent_is_back_in_shadow(quiet: Desk) -> None:
    approved(quiet, **SMALL)
    set_level(quiet, Level.SHADOW)
    assert quiet.execute() == "void"


def test_a_person_can_say_later_that_a_change_was_wrong(quiet: Desk) -> None:
    set_level(quiet, Level.ALONE)
    change = quiet.propose(**SMALL)
    assert quiet.execute() == "done"
    client = quiet.person("asha")
    token = quiet.form(client, change["id"])["form_token"]
    for expected in (303, 409):  # the second time changes nothing
        answer = client.post(
            f"/changes/{change['id']}/wrong", data={"form_token": token}, follow_redirects=False
        )
        assert answer.status_code == expected
        assert level(quiet) is Level.SUPERVISED


def test_the_stop_switch_stops_everything_until_a_person_resumes(quiet: Desk) -> None:
    approved(quiet, **SMALL)
    client = quiet.person("ben")
    token = re.findall(r'name="form_token" value="([^"]+)"', client.get("/").text)[0]
    client.post("/stop", data={"form_token": "x", "to": "stop"})
    assert not quiet.sql("select 1 from stop")
    client.post("/stop", data={"form_token": token, "to": "stop"})
    assert "stopped, by ben" in client.get("/").text
    assert quiet.execute() is None
    assert "stopped all agent changes" in quiet.send(**EDIT).json()["error"]
    client.post("/stop", data={"form_token": token, "to": "resume"})
    assert quiet.execute() == "done"


def test_the_numbers_in_the_documentation() -> None:
    text = (Path(__file__).parent.parent / "docs" / "earned-autonomy.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| ([\d.]+)% \| ([\d.]+)% \| (\d+) \|$", text, re.M)
    assert len(rows) == 5
    for rate, passes, survives in rows:
        bad = float(rate) / 100
        assert float(passes) == pytest.approx(100 * (1 - bad) ** VERIFIED_NEEDED, abs=0.06)
        assert int(survives) == round(1 / bad)


def test_every_live_change_needs_a_person_unless_the_target_says_otherwise() -> None:
    for impact, environment in product(Impact, Environment):
        outcome = outcome_for(Level.SUPERVISED, impact, environment, False)
        assert (outcome is Outcome.ALLOW) == (impact is Impact.I0)
        assert outcome >= required_outcome(impact, environment)


def test_production_can_never_be_unattended() -> None:
    with pytest.raises(ValueError, match="cannot be unattended"):
        Target(environment=Environment.PROD, unattended=True)

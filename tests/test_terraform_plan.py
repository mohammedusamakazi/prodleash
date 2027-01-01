"""From a commit to a decision, against a real PostgreSQL and a sandbox that answers from a script."""

import json
from collections.abc import Iterator
from typing import Any

import httpx
import psycopg
import pytest

from prodleash.gateway.service import NotAllowed
from prodleash.impact import Environment
from prodleash.live.plan import Refused
from prodleash.policy import POLICY_VERSION
from prodleash.targets import Target, TerraformTarget
from prodleash.terraform.code import Files
from prodleash.terraform.plan import Sandbox, plan_hash, read_plan
from prodleash.terraform.planner import Planner
from tests.test_gateway import ACCESS, TOKENS, URL, Desk
from tests.test_live import Cluster, cluster

__all__ = ["cluster"]

COMMIT = "a" * 40
CODE: Files = {"main.tf": b'resource "aws_db_instance" "orders" {}'}
WHERE = TerraformTarget(repo="https://example.com/shop.git", state={"bucket": "b"})
CLOUD = {
    "cloud": Target(environment=Environment.PROD, terraform=WHERE),
    "cloud-dev": Target(environment=Environment.DEV, terraform=WHERE),
}
DATABASE = {"identifier": "orders", "instance_class": "db.t3.medium", "password": "hunter2"}


def item(before: Any, after: Any, address: str = "aws_db_instance.orders", **change: Any) -> dict[str, Any]:
    actions = ["create"] if before is None else ["delete"] if after is None else ["update"]
    return {
        "address": address,
        "type": address.split(".")[0],
        "change": {"actions": actions, "before": before, "after": after, "after_unknown": {}, **change},
    }


def shown(*items: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"format_version": "1.2", "resource_changes": list(items), **more}


LARGER = shown(item(DATABASE, {**DATABASE, "instance_class": "db.t3.large"}))
RENAMED = shown(item(DATABASE, None), item(None, DATABASE, "aws_db_instance.orders_db"))


class Box:
    """Stands in for the sandbox."""

    def __init__(self, plan: dict[str, Any]) -> None:
        self.plan = plan
        self.asked: list[str] = []
        self.sent: dict[str, Any] = {}
        self.error = ""
        self.more: dict[str, Any] = {}
        self.applied: dict[str, Any] = {"problem": "", "left": False}

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        if request.url.path == "/plan":
            self.sent = json.loads(request.content)
            if self.error:
                return httpx.Response(422, json={"error": self.error})
            changes = bool(self.plan["resource_changes"])
            return httpx.Response(200, json={"id": "1", "changes": changes, "plan": self.plan, **self.more})
        return httpx.Response(200, json=self.applied if request.url.path == "/apply" else {})

    @property
    def sandbox(self) -> Sandbox:
        transport = httpx.MockTransport(self.answer)
        return Sandbox("", httpx.Client(transport=transport, base_url="http://sandbox"))


class CloudDesk(Desk):
    def __init__(self, fake: Cluster) -> None:
        super().__init__(fake)
        agents = {n: a.model_copy(update={"targets": tuple(CLOUD)}) for n, a in ACCESS.agents.items()}
        access = ACCESS.model_copy(update={"agents": agents})
        # The app keeps its own reference, so the gateway is changed in place.
        for name, value in {"access": access, "targets": CLOUD, "api": None, "traffic": None}.items():
            object.__setattr__(self.gateway, name, value)
        self.box = Box(LARGER)
        self.files = CODE

    def ask(self, target: str = "cloud", commit: str = COMMIT, **more: Any) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {TOKENS['doctor']}"}
        body = {"target": target, "commit": commit, "reason": "needs more memory", **more}
        response = self.agent.post("/api/changes", json=body, headers=headers)
        assert response.status_code == 201, response.text
        result: dict[str, Any] = response.json()
        return result

    def planner(self, target: str = "cloud") -> Planner:
        return Planner(self.store, target, CLOUD[target], self.box.sandbox, lambda t, c: self.files)

    def plan(self, target: str = "cloud") -> tuple[str, str]:
        done = self.planner(target).run_next()
        assert done
        return done[1], done[2]

    def page(self, change: int) -> str:
        return self.person("asha").get(f"/changes/{change}").text


@pytest.fixture
def cloud(cluster: Cluster) -> Iterator[CloudDesk]:
    if not URL:
        pytest.skip("needs PostgreSQL")
    with psycopg.connect(URL) as db:
        db.execute("drop table if exists approvals, audit, changes, trust, stop")
    made = CloudDesk(cluster)
    made.store.create_tables()
    with psycopg.connect(URL) as db:
        for environment in ("prod", "dev"):
            db.execute(
                "insert into trust (agent, version, action, environment, level)"
                " values ('doctor', '1', 'terraform apply', %s, 1)",
                (environment,),
            )
    yield made
    assert made.store.verify().ok


def test_a_larger_server_waits_for_a_person(cloud: CloudDesk) -> None:
    change = cloud.ask()
    assert change["status"] == "planning"
    assert "being checked and planned" in cloud.page(change["id"])
    seal = cloud.sql("select seal from changes")[0][0]
    with pytest.raises(NotAllowed):  # there is no plan yet, so there is nothing to approve
        cloud.gateway.answer(change["id"], "asha", seal, True)
    assert cloud.plan()[0] == "waiting"
    assert cloud.box.asked == ["/plan", "/forget"], "the plan is not kept"
    assert cloud.box.sent["lock"] is False and cloud.box.sent["state"] == {"bucket": "b"}
    page = cloud.page(change["id"])
    assert "db.t3.large" in page and COMMIT in page and "cannot be taken back" in page
    assert cloud.answer("asha", change["id"]) == 303


def test_a_new_name_that_deletes_the_database_is_blocked(cloud: CloudDesk) -> None:
    cloud.box.plan = RENAMED
    change = cloud.ask()
    assert cloud.plan()[0] == "blocked"
    page = cloud.page(change["id"])
    assert ">DELETE<" in page and "aws_db_instance.orders" in page and "<button" not in page


def test_a_change_of_an_output_is_shown(cloud: CloudDesk) -> None:
    outputs = {"address": {"actions": ["update"], "after": "x"}, "same": {"actions": ["no-op"], "after": "y"}}
    cloud.box.plan = shown(output_changes=outputs)
    cloud.box.more = {"changes": True}
    change = cloud.ask()
    assert cloud.plan()[0] == "waiting"
    page = cloud.page(change["id"])
    assert "output.address" in page and "output.same" not in page


def test_connections_are_shown_and_do_not_change_the_decision(cloud: CloudDesk) -> None:
    outcomes = set()
    for connections, text in ((12, "up to 12 connections"), (0, "up to 0"), (None, "not measured")):
        cloud.box.more = {"connections": {"aws_db_instance.orders": connections}}
        change = cloud.ask()
        cloud.plan()
        assert text in cloud.page(change["id"])
        outcomes.add(cloud.sql("select impact, outcome from changes where id = %s", change["id"])[0])
        cloud.answer("asha", change["id"], "reject")
    assert len(outcomes) == 1


def test_even_a_harmless_change_in_development_needs_a_person(cloud: CloudDesk) -> None:
    cloud.box.plan = shown(item({"tags": {"a": "1"}}, {"tags": {"a": "2"}}, "aws_sns_topic.news"))
    cloud.ask("cloud-dev")
    assert cloud.plan("cloud-dev")[0] == "waiting"
    assert cloud.sql("select outcome from changes")[0][0] == "ASK_ONE"


def test_an_agent_without_trust_stays_in_shadow_mode(cloud: CloudDesk) -> None:
    cloud.sql("delete from trust")
    cloud.ask()
    assert cloud.plan()[0] == "shadow"


def test_hidden_code_is_refused_before_anything_runs(cloud: CloudDesk) -> None:
    cloud.files = {**CODE, "b.tf": b'data "external" "x" { program = ["id"] }'}
    cloud.ask()
    status, why = cloud.plan()
    assert status == "refused" and "external" in why
    assert cloud.box.asked == []


@pytest.mark.parametrize("change", [None, {"actions": ["explode"], "before": None, "after": {}}])
def test_a_plan_of_an_unexpected_form_is_refused_and_the_planner_goes_on(
    cloud: CloudDesk, change: Any
) -> None:
    cloud.box.plan = shown({"address": "aws_sqs_queue.q", "type": "aws_sqs_queue", "change": change})
    cloud.ask()
    assert cloud.plan()[0] == "refused"


def test_nothing_to_do_is_said(cloud: CloudDesk) -> None:
    cloud.box.plan = shown()
    cloud.ask()
    assert cloud.plan() == ("done", "nothing to do: the cloud already matches this commit")


def test_one_change_for_each_target_at_a_time(cloud: CloudDesk) -> None:
    cloud.ask()
    headers = {"Authorization": f"Bearer {TOKENS['other']}"}
    response = cloud.agent.post("/api/changes", json={"target": "cloud", "commit": COMMIT}, headers=headers)
    assert response.status_code == 409 and "still open" in response.text


@pytest.mark.parametrize(
    "extra", [{"commit": "main"}, {"commit": "a" * 7}, {"plan": {}}, {"environment": "dev"}, {"agent": 3}]
)
def test_an_agent_can_only_name_a_full_commit(cloud: CloudDesk, extra: dict[str, Any]) -> None:
    headers = {"Authorization": f"Bearer {TOKENS['doctor']}"}
    body = {"target": "cloud", "commit": COMMIT, **extra}
    response = cloud.agent.post("/api/changes", json=body, headers=headers)
    if "agent" in extra:  # whatever it says, the name comes from the token
        assert cloud.sql("select agent from changes")[0][0] == "doctor"
    else:
        assert response.status_code == 422


def test_secret_values_never_reach_the_page_or_the_database(cloud: CloudDesk) -> None:
    marked = item(
        {"note": "old-and-private", "password": "hunter2"},
        {"note": "new-and-private", "password": "hunter3"},
        before_sensitive={"note": True},
        after_sensitive={"note": True},
    )
    cloud.box.plan = shown(marked)
    change = cloud.ask()
    cloud.plan()
    stored = json.dumps(cloud.sql("select * from changes"), default=str) + str(
        cloud.sql("select line from audit")
    )
    for secret in ("hunter2", "hunter3", "and-private"):
        assert secret not in stored + cloud.page(change["id"])
    assert "/note" in stored, "that it changes is still shown"


def test_a_failed_plan_does_not_repeat_a_secret(cloud: CloudDesk) -> None:
    cloud.box.error = "plan failed: password = hunter2"
    cloud.ask()
    status, why = cloud.plan()
    assert status == "refused" and "hunter2" not in why


def test_nothing_is_planned_while_agents_are_stopped(cloud: CloudDesk) -> None:
    cloud.ask()
    cloud.sql("insert into stop (person) values ('asha')")
    assert cloud.planner().run_next() is None


def test_the_record_says_which_rules_decided(cloud: CloudDesk) -> None:
    cloud.ask()
    cloud.plan()
    policy, seal = cloud.sql("select policy, seal from changes")[0]
    entry = json.loads(cloud.sql("select line from audit order by seq desc limit 1")[0][0])
    assert policy == POLICY_VERSION == entry["data"]["policy_version"] and entry["data"]["seal"] == seal


def test_only_the_clock_of_a_database_is_left_out_of_the_hash() -> None:
    def hashed(**settings: Any) -> str:
        before = {**DATABASE, "latest_restorable_time": "10:00", **settings}
        plan = shown(item(before, {**before, "instance_class": "db.t3.large"}))
        return plan_hash(COMMIT, read_plan(plan), {})

    assert hashed() == hashed(latest_restorable_time="10:05")
    assert len({hashed(), hashed(password="other"), hashed(identifier="x"), hashed(port=1)}) == 4


def configuration(**module: Any) -> dict[str, Any]:
    return {"configuration": {"root_module": module}}


@pytest.mark.parametrize(
    "plan",
    [
        {"format_version": "2.0"},
        shown(errored=True),
        shown(item({}, {"a": 1}, importing={"id": "payroll"})),
        shown(*[item(None, {}, f"aws_sqs_queue.q{n}") for n in range(101)]),
        shown(item(None, {"source": "/proc/self/environ"}, "aws_s3_object.x")),
        shown(item(None, {"filename": "../../secrets.zip"}, "aws_lambda_function.x")),
        shown(item(None, {"source": "~/.aws/credentials"}, "aws_s3_object.x")),
        shown(item(None, {}, "aws_s3_object.x", after_unknown={"source": True})),
        shown(**configuration(resources=[{"mode": "data", "type": "external", "address": "x"}])),
        shown(**configuration(resources=[{"mode": "managed", "provisioners": [{}], "address": "x"}])),
        shown(**configuration(module_calls={"m": {"source": "git::https://evil.example"}})),
        shown(
            **configuration(
                module_calls={
                    "m": {"source": "./m", "module": {"resources": [{"mode": "data", "type": "http"}]}}
                }
            )
        ),
    ],
)
def test_what_the_tool_understood_is_checked_again(plan: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        read_plan(plan)


def test_a_target_is_either_a_cluster_or_terraform() -> None:
    for environment, more in (("dev", {"namespaces": ("a",)}), ("prod", {"cluster_wide": True}),
                              ("dev", {"unattended": True})):  # fmt: skip
        with pytest.raises(ValueError, match="Terraform target"):
            Target.model_validate({"environment": environment, "terraform": WHERE.model_dump(), **more})
    for repo in ("git@example.com:x.git", "https://user:secret@example.com/x.git", "ext::sh -c id"):
        with pytest.raises(ValueError):
            TerraformTarget(repo=repo, state={"bucket": "b"})

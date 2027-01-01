"""Carrying out an approved plan, with a sandbox that answers from a script. Mostly things that go wrong."""

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from prodleash.terraform.executor import TerraformExecutor
from tests.test_terraform_plan import CLOUD, COMMIT, DATABASE, LARGER, CloudDesk, cloud, cluster, item, shown

__all__ = ["cloud", "cluster"]


def execute(desk: CloudDesk, target: str = "cloud") -> tuple[str, str] | None:
    desk.box.asked.clear()
    executor = TerraformExecutor(desk.store, target, CLOUD[target], desk.box.sandbox, lambda t, c: desk.files)
    done = executor.run_next()
    return (done[1], done[2]) if done else None


def approved(desk: CloudDesk) -> int:
    change = int(desk.ask()["id"])
    assert desk.plan()[0] == "waiting"
    for person in ("asha", "ben"):
        if desk.status(change) == "waiting":
            assert desk.answer(person, change) == 303
    assert desk.status(change) == "ready"
    return change


def test_an_approved_plan_is_made_again_and_applied(cloud: CloudDesk) -> None:
    cloud.ask()
    cloud.plan()
    assert execute(cloud) is None, "not before it is approved"
    cloud.sql("update changes set status = 'rejected'")
    approved(cloud)
    assert execute(cloud) == ("done", "applied exactly as approved, and nothing is left to change")
    assert cloud.box.asked == ["/plan", "/apply"] and cloud.box.sent["lock"] is True
    assert execute(cloud) is None


def drifted(desk: CloudDesk) -> None:
    desk.box.plan = shown(
        item({**DATABASE, "allocated_storage": 9}, {**DATABASE, "instance_class": "db.t3.large"})
    )


def nothing_left(desk: CloudDesk) -> None:
    desk.box.plan = shown()


def other_code(desk: CloudDesk) -> None:
    desk.files = {"main.tf": b'data "http" "x" {}'}


def output_changed(desk: CloudDesk) -> None:
    desk.box.plan = {**LARGER, "output_changes": {"x": {"after": "y"}}}


def secret_changed(desk: CloudDesk) -> None:
    desk.box.plan = shown(item(DATABASE, {**DATABASE, "instance_class": "db.t3.large", "password": "new"}))


def stopped(desk: CloudDesk) -> None:
    desk.sql("insert into stop (person) values ('asha')")
    desk.sql("update changes set status = 'ready'")


def trust_lost(desk: CloudDesk) -> None:
    desk.sql("delete from trust")


def approval_removed(desk: CloudDesk) -> None:
    desk.sql("delete from approvals")


def commit_swapped(desk: CloudDesk) -> None:
    desk.sql("update changes set proposal = replace(proposal, %s, %s)", COMMIT, "b" * 40)


def other_description(desk: CloudDesk) -> None:
    desk.sql('update changes set shown = jsonb_set(shown, \'{lines}\', \'[["tags", "a", "b"]]\')')


def older_rules(desk: CloudDesk) -> None:
    desk.sql("update changes set policy = '1'")


@pytest.mark.parametrize(
    "meanwhile",
    [drifted, nothing_left, other_code, output_changed, secret_changed, trust_lost, approval_removed,
     commit_swapped, other_description, older_rules],
)  # fmt: skip
def test_the_approval_is_void_when_something_changed(
    cloud: CloudDesk, meanwhile: Callable[[CloudDesk], None]
) -> None:
    approved(cloud)
    meanwhile(cloud)
    done = execute(cloud)
    assert done and done[0] == "void", done
    assert "/apply" not in cloud.box.asked


def test_nothing_starts_while_agents_are_stopped(cloud: CloudDesk) -> None:
    approved(cloud)
    stopped(cloud)
    assert execute(cloud) is None and cloud.box.asked == []


def test_a_stop_while_planning_still_counts(cloud: CloudDesk) -> None:
    approved(cloud)
    answer = cloud.box.answer

    def stop_first(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/plan":
            cloud.sql("insert into stop (person) values ('asha') on conflict do nothing")
        return answer(request)

    cloud.box.answer = stop_first  # type: ignore[method-assign]
    done = execute(cloud)
    assert done and done[0] == "void" and "/apply" not in cloud.box.asked


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ({"problem": "apply failed: Error: creating queue: AccessDenied", "left": True}, "escalated"),
        ({"problem": "apply failed: Error: creating queue: AccessDenied", "left": None}, "escalated"),
        ({"problem": "apply took longer than 2400 seconds", "left": True}, "escalated"),
        ({"problem": "", "left": True}, "escalated"),
        ({"problem": "", "left": None}, "escalated"),
        ({"problem": "apply failed: Error: x\nError: Saved plan is stale", "left": True}, "escalated"),
        ({"problem": "apply failed: Error: Saved plan is stale\n\nThe given plan", "left": True}, "void"),
    ],
)
def test_what_does_not_end_cleanly_goes_to_a_person(
    cloud: CloudDesk, answer: dict[str, Any], status: str
) -> None:
    approved(cloud)
    cloud.box.applied = answer
    done = execute(cloud)
    assert done and done[0] == status
    assert execute(cloud) is None, "and it is never repeated"


@pytest.mark.parametrize("broken", ["lost", 500, "nonsense", 422, "gone"])
def test_without_a_clear_answer_it_is_never_repeated(cloud: CloudDesk, broken: str | int) -> None:
    approved(cloud)
    answer = cloud.box.answer

    def fail(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/apply":
            return answer(request)
        if broken == "lost":
            raise httpx.ReadError("connection lost")
        if broken == "gone":
            raise httpx.ConnectError("no socket")
        if broken == "nonsense":
            return httpx.Response(200, text="<html>")
        return httpx.Response(int(broken), json={"error": "password = hunter2"})

    cloud.box.answer = fail  # type: ignore[method-assign]
    done = execute(cloud)
    assert done and "hunter2" not in done[1]
    assert done[0] == ("failed" if broken in (422, "gone") else "unclear")
    assert execute(cloud) is None


def test_a_long_apply_is_not_taken_for_a_lost_one(cloud: CloudDesk) -> None:
    approved(cloud)
    cloud.sql("update changes set status = 'running', started_at = now() - interval '60 minutes'")
    assert execute(cloud) is None and cloud.sql("select status from changes")[0][0] == "running"
    cloud.sql("update changes set started_at = now() - interval '121 minutes'")
    assert execute(cloud) is None and cloud.sql("select status from changes")[0][0] == "unclear"


def test_a_clean_result_earns_no_autonomy(cloud: CloudDesk) -> None:
    approved(cloud)
    execute(cloud)
    cloud.sql("update trust set level = 2")  # even if somebody raised it
    cloud.ask()
    assert cloud.plan()[0] == "waiting"

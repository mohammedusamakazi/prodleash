"""What happens after a change: verified, undone, or handed to a person."""

from typing import Any

import httpx
import pytest

from prodleash.live.plan import Proposal, merge_patch
from prodleash.undo import Applied, CannotUndo, difference, take_back
from tests.test_gateway import Desk, cluster, desk
from tests.test_live import EDIT, Cluster, create, deployment, obj, service

__all__ = ["cluster", "desk"]

NEW_IMAGE = {"spec": {"template": {"spec": {"containers": [{"name": "c", "image": "shop:2"}]}}}}
ROLLOUT = {
    "operation": "patch",
    "api_version": "apps/v1",
    "kind": "Deployment",
    "name": "till",
    "patch": NEW_IMAGE,
}


def find(desk: Desk, kind: str, name: str) -> dict[str, Any]:
    return next(o for o in desk.cluster.objects if (o["kind"], o["metadata"]["name"]) == (kind, name))


def roll_out(desk: Desk, ready: int = 2) -> None:
    status = {"observedGeneration": 1, "replicas": 2, "updatedReplicas": 2, "availableReplicas": ready}
    till = find(desk, "Deployment", "till")
    till["metadata"]["generation"], till["status"] = 1, status


@pytest.fixture
def shop(desk: Desk) -> Desk:
    ready = {"conditions": [{"type": "Ready", "status": "True"}]}
    pods = [obj("Pod", f"till-{i}", metadata={"labels": {"app": "till"}}, status=ready) for i in range(2)]
    desk.cluster.objects += [deployment("till", image="shop:1"), service("till"), *pods]
    desk.cluster.rates["till"] = 20
    roll_out(desk)
    return desk


def approved(desk: Desk, **body: Any) -> int:
    change = desk.propose(**body)
    if change["status"] == "waiting":
        for name in ("asha", "ben")[: 2 if change["outcome"] == "ASK_TWO" else 1]:
            desk.answer(name, change["id"])
    return int(change["id"])


def image(desk: Desk) -> str:
    return str(find(desk, "Deployment", "till")["spec"]["template"]["spec"]["containers"][0]["image"])


def test_a_good_change_is_watched_and_then_verified(shop: Desk) -> None:
    approved(shop, **ROLLOUT)
    assert shop.execute() == "verified"
    assert shop.waited >= 30 and image(shop) == "shop:2"


def test_a_version_that_never_starts_is_undone(shop: Desk) -> None:
    def react() -> None:
        roll_out(shop, ready=0 if image(shop) == "shop:2" else 2)

    shop.cluster.after_write = react
    approved(shop, **ROLLOUT)
    assert shop.execute() == "undone"
    assert image(shop) == "shop:1"
    assert "0 available" in shop.explanation


def test_a_slow_start_is_not_a_failure(shop: Desk) -> None:
    shop.cluster.after_write = lambda: roll_out(shop, ready=0)
    shop.tick = lambda now: roll_out(shop, ready=2 if now > 80 else 0)
    approved(shop, **ROLLOUT)
    assert shop.execute() == "verified"


def test_a_service_that_loses_its_pods_is_undone_quickly(shop: Desk) -> None:
    approved(shop, **{**EDIT, "name": "till"})
    assert shop.execute() == "undone"
    assert find(shop, "Service", "till")["spec"]["selector"] == {"app": "till"}
    assert "no ready pods" in shop.explanation
    assert shop.waited < 60


def test_a_loss_of_traffic_is_undone(shop: Desk) -> None:
    shop.cluster.after_write = lambda: shop.cluster.rates.update(till=20 if image(shop) == "shop:1" else 3)
    approved(shop, **ROLLOUT)
    assert shop.execute() == "undone"
    assert "fell from 20 to 3" in shop.explanation


def test_a_setting_someone_changed_since_is_left_alone(shop: Desk) -> None:
    def hotfix(now: float) -> None:
        roll_out(shop, ready=0)
        find(shop, "Deployment", "till")["spec"]["template"]["spec"]["containers"][0]["image"] = "shop:hotfix"

    shop.cluster.after_write = lambda: roll_out(shop, ready=0)
    shop.tick = hotfix
    approved(shop, **ROLLOUT)
    assert shop.execute() == "escalated"
    assert image(shop) == "shop:hotfix"
    assert "someone changed" in shop.explanation


def test_an_unrelated_edit_survives_the_undo(shop: Desk) -> None:
    def react() -> None:
        till = find(shop, "Deployment", "till")
        roll_out(shop, ready=0 if image(shop) == "shop:2" else 2)
        if image(shop) == "shop:2":
            till["spec"]["replicas"] = 2
            till["metadata"].setdefault("labels", {})["team"] = "till"

    shop.cluster.after_write = react
    approved(shop, **ROLLOUT)
    assert shop.execute() == "undone"
    assert find(shop, "Deployment", "till")["metadata"]["labels"] == {"team": "till"}


def test_what_cannot_be_undone_goes_to_a_person(shop: Desk) -> None:
    status = {"observedGeneration": 1, "replicas": 1, "updatedReplicas": 1, "availableReplicas": 1}
    database = find(shop, "StatefulSet", "db")
    database["spec"]["replicas"], database["status"] = 1, status
    shop.cluster.after_write = lambda: find(shop, "StatefulSet", "db")["status"].update(availableReplicas=0)
    patch = {"spec": {"template": {"spec": {"containers": [{"name": "c", "image": "db:2"}]}}}}
    body = {
        "operation": "patch",
        "api_version": "apps/v1",
        "kind": "StatefulSet",
        "name": "db",
        "patch": patch,
    }
    approved(shop, **body)
    assert shop.execute() == "escalated"
    assert "no tested way" in shop.explanation
    assert len(shop.cluster.writes) == 1


def test_an_undo_that_does_not_help_is_reported(shop: Desk) -> None:
    shop.cluster.after_write = lambda: roll_out(shop, ready=0)
    approved(shop, **ROLLOUT)
    assert shop.execute() == "escalated"
    assert image(shop) == "shop:1" and "not healthy again" in shop.explanation


def test_if_the_cluster_cannot_be_read_afterwards_nothing_is_undone_blindly(shop: Desk) -> None:
    shop.cluster.after_write = lambda: shop.cluster.forbidden.add("Pod")
    approved(shop, **ROLLOUT)
    assert shop.execute() == "escalated"
    assert "not known" in shop.explanation and len(shop.cluster.writes) == 1


def test_something_already_broken_is_not_blamed_on_the_change(shop: Desk) -> None:
    roll_out(shop, ready=0)
    approved(shop, **ROLLOUT)
    assert shop.execute() == "verified"  # traffic and pods were fine before, and still are


def test_a_deleted_deployment_comes_back_if_its_service_goes_down(shop: Desk) -> None:
    def react() -> None:
        there = any(
            o["kind"] == "Deployment" and o["metadata"]["name"] == "till" for o in shop.cluster.objects
        )
        state = "True" if there else "False"
        for pod in (o for o in shop.cluster.objects if o["kind"] == "Pod"):
            pod["status"]["conditions"][0]["status"] = state

    shop.cluster.after_write = react
    approved(shop, operation="delete", api_version="apps/v1", kind="Deployment", name="till")
    assert shop.execute() == "undone"
    assert image(shop) == "shop:1"


def test_a_target_handles_one_change_at_a_time(shop: Desk) -> None:
    approved(shop, **ROLLOUT)
    approved(shop, **EDIT)
    others: list[str | None] = []

    def meanwhile(now: float) -> None:
        if not others:
            others.append(None)
            tick, shop.tick = shop.tick, lambda now: None
            others[0] = shop.execute()
            shop.tick = tick

    shop.tick = meanwhile
    assert shop.execute() == "verified"
    assert others == [None]
    assert len(shop.cluster.writes) == 1


def test_undo_tries_again_when_only_the_status_moved(shop: Desk) -> None:
    normal, conflicts = shop.cluster._write, [3]

    def busy(request: httpx.Request, *rest: Any) -> httpx.Response:
        if len(shop.cluster.writes) >= 1 and conflicts[0]:
            conflicts[0] -= 1
            return httpx.Response(409, json={"message": "conflict"})
        return normal(request, *rest)

    shop.cluster._write = busy  # type: ignore[method-assign]
    approved(shop, **{**EDIT, "name": "till"})
    assert shop.execute() == "undone"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"a": 1}, {"a": 2}),
        ({"a": {"b": 1, "c": 2}}, {"a": {"b": 1}}),
        ({}, {"a": {"b": []}}),
        ({"a": [1, 2]}, {"a": [2]}),
        ({"a": {"b": 1}}, {"a": 5}),
        ({"a": 5}, {"a": {"b": 1}}),
        ({"a": {"b": 1}}, {"a": {}}),
    ],
)
def test_a_difference_can_be_applied_both_ways(old: Any, new: Any) -> None:
    assert merge_patch(old, difference(old, new)) == new
    assert merge_patch(new, difference(new, old)) == old
    assert merge_patch(new, take_back(old, new, new)) == old


def test_what_others_added_since_is_kept() -> None:
    before: dict[str, Any] = {"metadata": {}, "data": {"A": "1"}}
    after = {"metadata": {"labels": {"x": "1"}}, "data": {"A": "2", "B": "1"}}
    now = {"metadata": {"labels": {"x": "1", "theirs": "2"}}, "data": {"A": "2", "B": "1", "C": "3"}}
    assert merge_patch(now, take_back(before, after, now)) == {
        "metadata": {"labels": {"theirs": "2"}},
        "data": {"A": "1", "C": "3"},
    }


@pytest.mark.parametrize("edited", [False, True])
def test_a_new_object_is_only_removed_if_nobody_else_touched_it(cluster: Cluster, edited: bool) -> None:
    cluster.writable = True
    api, _ = cluster.clients()
    path = "/api/v1/namespaces/shop/configmaps"
    manifest = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "new", "namespace": "shop"}}
    made = api._send("POST", path, json={**manifest, "data": {"A": "1"}})
    proposal = Proposal.model_validate(
        {"agent": "a", "target": "shop", "operation": "create", "api_version": "v1", "kind": "ConfigMap",
         "name": "new", "namespace": "shop", "manifest": manifest}
    )  # fmt: skip
    if edited:
        cluster.objects[-1]["data"] = {"A": "theirs"}
        with pytest.raises(CannotUndo, match="someone changed"):
            Applied(proposal, None, made).undo(api)
    else:
        Applied(proposal, None, made).undo(api)
    assert any(o["metadata"]["name"] == "new" for o in cluster.objects) is edited


@pytest.mark.parametrize(("ready", "expected"), [(1, "verified"), (0, "undone")])
def test_a_new_workload_has_to_start(shop: Desk, ready: int, expected: str) -> None:
    def react() -> None:
        for o in shop.cluster.objects:
            if o["metadata"]["name"] == "new":
                o["status"] = {"observedGeneration": 1, "updatedReplicas": 1, "availableReplicas": ready}

    shop.cluster.after_write = react
    template = {
        "metadata": {"labels": {"app": "new"}},
        "spec": {"containers": [{"name": "c", "image": "a:1"}]},
    }
    approved(
        shop, target="dev", **create("Deployment", "apps/v1", spec={"replicas": 1, "template": template})
    )
    assert shop.execute("dev") == expected

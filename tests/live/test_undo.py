"""Changes that go well or badly on a real cluster. Changes only dev."""

import json
from typing import Any

from tests.live.test_cluster import kubectl
from tests.live.test_execution import approve, execute, propose, web

__all__ = ["web"]
ORDERS = {"operation": "patch", "api_version": "apps/v1", "kind": "Deployment", "name": "orders"}


def container(where: str, **changes: Any) -> dict[str, Any]:
    live = json.loads(kubectl("get", "deployment/orders", "-n", where, "-o", "json"))
    first = {**live["spec"]["template"]["spec"]["containers"][0], **changes}
    return {"spec": {"template": {"spec": {"containers": [first]}}}}


def go(web: Any, where: str, **body: Any) -> str:
    change = propose(web, where, **body)
    if change["status"] == "waiting":
        approve(web, change["id"])
    return execute(where)


def test_the_applications_still_run_under_the_lock() -> None:
    kubectl("rollout", "restart", "deployment/orders", "-n", "shop-dev")
    kubectl("rollout", "status", "deployment/orders", "-n", "shop-dev", "--timeout=90s")


def test_a_good_rollout_is_verified(web: Any) -> None:
    env = [{"name": "GREETING", "value": "hello"}]
    assert "verified" in go(web, "shop-dev", **ORDERS, patch=container("shop-dev", env=env))


def test_a_version_that_does_not_exist_is_undone(web: Any) -> None:
    bad = container("shop-dev", image="python:0.0.0-does-not-exist")
    assert "undone" in go(web, "shop-dev", **ORDERS, patch=bad)
    image = kubectl("get", "deployment/orders", "-n", "shop-dev", "-o",
                    "jsonpath={.spec.template.spec.containers[0].image}")  # fmt: skip
    assert image == "python:3.12.16-slim-trixie"


def test_a_new_deployment_that_never_starts_is_removed(web: Any) -> None:
    container = {"name": "c", "image": "python:0.0.0-does-not-exist"}
    labels = {"app": "newcomer"}
    manifest = {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": "newcomer", "namespace": "shop-dev"},
        "spec": {"selector": {"matchLabels": labels},
                 "template": {"metadata": {"labels": labels}, "spec": {"containers": [container]}}},
    }  # fmt: skip
    body = {**ORDERS, "operation": "create", "name": "newcomer", "manifest": manifest}
    assert "undone" in go(web, "shop-dev", **body)
    assert kubectl("get", "deployment/newcomer", "-n", "shop-dev", "--ignore-not-found") == ""


def test_a_deleted_deployment_that_was_needed_comes_back(web: Any) -> None:
    assert "undone" in go(web, "shop-dev", **{**ORDERS, "operation": "delete"})
    ready = kubectl(
        "get", "deployment/orders", "-n", "shop-dev", "-o", "jsonpath={.status.availableReplicas}"
    )
    assert ready == "2"

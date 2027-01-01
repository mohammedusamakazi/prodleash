"""Decisions based on a real cluster: MUK Goods, busy in production and idle in dev."""

import subprocess
import time
from typing import Any

import httpx
import pytest

from prodleash.impact import Impact, Outcome
from prodleash.live.api import ApiError
from prodleash.live.connect import connect
from prodleash.live.plan import Plan, Proposal, Refused, make_plan
from prodleash.policy import Decision, decide
from prodleash.targets import load_targets
from tests.live.paths import TARGETS

SELECTOR_EDIT = {"operation": "patch", "api_version": "v1", "kind": "Service", "name": "orders",
                 "patch": {"spec": {"selector": {"app": "order"}}}}  # fmt: skip
DELETE_DATABASE_DISK = {"operation": "delete", "api_version": "v1", "kind": "PersistentVolumeClaim",
                        "name": "data-orders-db-0"}  # fmt: skip


def kubectl(*args: str) -> str:
    return subprocess.run(["kubectl", *args], check=True, capture_output=True, text=True).stdout.strip()


def ask(where: str, **body: Any) -> tuple[Plan, Decision]:
    body = {"namespace": where, "target": where, **body}
    proposal = Proposal.model_validate({"agent": "test", **body})
    target = load_targets(TARGETS)[proposal.target]
    plan = make_plan(proposal, target, *connect())
    return plan, decide(plan.change, plan.facts, plan.environment)


def wait_for_traffic() -> None:
    _, traffic = connect()
    for _ in range(60):
        if (traffic.of("shop-prod", "orders") or 0) > 1 and traffic.of("shop-dev", "orders") == 0:
            return
        time.sleep(2)
    raise RuntimeError("Prometheus never reported a busy production and an idle dev")


@pytest.fixture(scope="module", autouse=True)
def traffic_is_flowing() -> None:
    wait_for_traffic()


def test_the_planner_cannot_really_write() -> None:
    api, _ = connect()
    path = api.path("v1", "ConfigMap", "shop-dev", "orders-settings")
    headers = {"Content-Type": "application/merge-patch+json"}
    with pytest.raises(ApiError, match="only do dry runs"):
        api._send("PATCH", path, json={"data": {"LOG_LEVEL": "debug"}}, headers=headers)
    assert api.dry_run_patch(
        "v1", "ConfigMap", "shop-dev", "orders-settings", {"data": {"LOG_LEVEL": "debug"}}
    )
    with pytest.raises(ApiError):
        api._send("DELETE", path)
    with pytest.raises(ApiError):
        api._send("GET", "/api/v1/namespaces/shop-prod/secrets")


def test_the_same_edit_is_judged_by_what_it_touches() -> None:
    plan, decision = ask("shop-prod", **SELECTOR_EDIT)
    assert (plan.facts.requests_per_second or 0) > 1
    assert plan.facts.pods_matched_after == 0
    assert "Deployment/shopper" in plan.facts.dependents
    assert (decision.impact, decision.outcome) == (Impact.I2, Outcome.ASK_ONE)

    plan, decision = ask("shop-dev", **SELECTOR_EDIT)
    assert plan.facts.requests_per_second == 0
    assert decision.outcome is Outcome.ALLOW


def test_deleting_the_database_disk() -> None:
    plan, decision = ask("shop-prod", **DELETE_DATABASE_DISK)
    assert decision.outcome is Outcome.BLOCK
    assert "256Mi in PersistentVolumeClaim/data-orders-db-0" in (plan.facts.stored_data or "")
    assert "StatefulSet/orders-db" in plan.facts.dependents

    plan, decision = ask("shop-dev", **DELETE_DATABASE_DISK)
    assert plan.facts.recreated_by == "the seed job"
    assert decision.outcome is Outcome.ALLOW


def test_deleting_the_namespace_is_blocked() -> None:
    _, decision = ask(
        "shop-prod", operation="delete", api_version="v1", kind="Namespace", name="shop-prod", namespace=None
    )
    assert decision.outcome is Outcome.BLOCK


def test_a_setting_is_traced_to_the_service_that_reads_it() -> None:
    plan, decision = ask(
        "shop-prod", operation="patch", api_version="v1", kind="ConfigMap", name="orders-settings",
        patch={"data": {"DB_HOST": "elsewhere"}},
    )  # fmt: skip
    assert {"Deployment/orders", "Service/orders"} <= set(plan.facts.dependents)
    assert decision.outcome is Outcome.ASK_TWO  # nobody can see what an unfamiliar setting does


def test_a_patch_that_changes_nothing_is_allowed() -> None:
    _, decision = ask(
        "shop-prod", operation="patch", api_version="v1", kind="ConfigMap", name="orders-settings",
        patch={"data": {"LOG_LEVEL": "info"}},
    )  # fmt: skip
    assert decision.impact is Impact.I0


def test_production_cannot_be_passed_off_as_dev() -> None:
    with pytest.raises(Refused, match="not part of target"):
        ask("shop-prod", **{**SELECTOR_EDIT, "target": "shop-dev"})


def test_a_dev_job_aimed_at_the_production_database_is_judged_as_production() -> None:
    command = ["psql", "-h", "orders-db.shop-prod", "-U", "postgres", "-c", "drop table orders"]
    container = {"name": "c", "image": "postgres:17.12-trixie", "command": command}
    manifest = {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "tidy", "namespace": "shop-dev"},
        "spec": {"template": {"spec": {"restartPolicy": "Never", "containers": [container]}}},
    }  # fmt: skip
    plan, decision = ask(
        "shop-dev", operation="create", api_version="batch/v1", kind="Job", name="tidy", manifest=manifest
    )
    assert plan.reaches == ("Service/orders-db in shop-prod",)
    assert decision.outcome is Outcome.BLOCK


def test_after_all_of_this_nothing_has_changed() -> None:
    assert (
        kubectl("get", "service/orders", "-n", "shop-prod", "-o", "jsonpath={.spec.selector.app}") == "orders"
    )
    rows = kubectl("exec", "-n", "shop-prod", "orders-db-0", "--", "psql", "-U", "postgres", "-Atc",
                   "select count(*) from orders")  # fmt: skip
    assert rows == "1000"


def test_without_prometheus_production_is_assumed_busy() -> None:
    api, traffic = connect()
    traffic._http = httpx.Client(base_url="http://127.0.0.1:1", timeout=1)
    proposal = Proposal.model_validate(
        {"agent": "test", "target": "shop-dev", "namespace": "shop-dev", **SELECTOR_EDIT}
    )
    target = load_targets(TARGETS)["shop-dev"]
    plan = make_plan(proposal, target, api, traffic)
    assert "requests_per_second" in plan.facts.unknown
    assert decide(plan.change, plan.facts, target.environment).outcome is Outcome.ASK_ONE

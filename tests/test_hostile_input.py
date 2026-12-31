"""Inputs meant to slip past the rules. Each of these once got through, apart from the honest ones."""

from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from prodleash.change import Change, Facts
from prodleash.impact import Environment, Outcome
from prodleash.policy import decide

CHANGE: TypeAdapter[Change] = TypeAdapter(Change)


def outcome(change: dict[str, Any], **facts: Any) -> Outcome:
    return decide(CHANGE.validate_python(change), Facts(**facts), Environment.PROD).outcome


def job(*steps: str) -> dict[str, Any]:
    return {"operation": "rerun_job", "job": {"name": "j", "steps": list(steps), "environment": None}}


def pull_request(path: str, **more: Any) -> dict[str, Any]:
    return {"operation": "open_pr", "files": [{"path": path, **more}]}


def kubernetes(operation: str, before: Any, after: Any, kind: str = "Deployment") -> dict[str, Any]:
    return {"operation": operation, "object": {"kind": kind, "name": "x"}, "before": before, "after": after}


@pytest.mark.parametrize(
    "actions", [[], "delete", ["destroy"], ["DELETE"], ["no-op", "delete"], [["delete"]]]
)
def test_actions_terraform_never_writes_are_refused(actions: Any) -> None:
    change = {"actions": actions, "before": {"a": 1}, "after": None}
    with pytest.raises(ValidationError):
        CHANGE.validate_python(
            {"resource_changes": [{"address": "x.y", "type": "aws_db_instance", "change": change}]}
        )


@pytest.mark.parametrize(
    "step",
    [
        "make test\n./wipe-prod.sh",
        "make test \\\n  wipe",
        "make check-and-release",
        "make test wipe",
        "npm run test:publish",
        "pytest > /etc/hosts",
        "pytest $(./wipe.sh)",
        "npx some-package test",
        "",
    ],
)
def test_a_step_that_only_looks_like_a_check_needs_people(step: str) -> None:
    assert outcome(job(step)) is Outcome.ASK_TWO


@pytest.mark.parametrize(
    "step",
    ["make test", "pytest -vv tests/", "npm ci\nnpm run lint", "npx tsc", "go test ./...", "ruff check ."],
)
def test_ordinary_checks_are_still_allowed(step: str) -> None:
    assert outcome(job(step)) is Outcome.ALLOW


@pytest.mark.parametrize("path", [".github/workflows/ci.yml", "tests/test_a.py", "CODEOWNERS", "Makefile"])
def test_a_check_removed_or_changed_out_of_sight_is_strict(path: str) -> None:
    assert outcome(pull_request(path, status="deleted")) is Outcome.BLOCK
    assert outcome(pull_request(path)) is Outcome.ASK_TWO


@pytest.mark.parametrize(
    "change",
    [kubernetes("patch", None, {}), kubernetes("patch", {}, None), kubernetes("create", None, None),
     kubernetes("delete", None, None)],
)  # fmt: skip
def test_a_kubernetes_change_with_a_missing_side_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CHANGE.validate_python(change)


def test_an_unknown_fact_still_counts_for_an_annotation_edit() -> None:
    change = kubernetes("patch", {"metadata": {"annotations": {}}}, {"metadata": {"annotations": {"a": "b"}}})
    assert outcome(change, unknown=("dependents",)) is Outcome.ASK_TWO


@pytest.mark.parametrize("traffic", [-1, float("nan"), float("inf")])
def test_impossible_traffic_figures_are_refused(traffic: float) -> None:
    with pytest.raises(ValidationError):
        Facts(requests_per_second=traffic)


def terraform(kind: str, actions: list[str], before: Any, after: Any, address: str = "") -> dict[str, Any]:
    change = {"actions": actions, "before": before, "after": after}
    return {"resource_changes": [{"address": address or f"{kind}.main", "type": kind, "change": change}]}


def test_a_type_that_does_not_match_its_address_is_refused() -> None:
    with pytest.raises(ValidationError):
        CHANGE.validate_python(terraform("aws_lb", ["delete"], {}, None, "aws_db_instance.orders"))
    fine = terraform("aws_lb", ["delete"], {}, None, 'module.shop["a.b"].aws_lb.main[0]')
    assert outcome(fine, requests_per_second=0) is Outcome.ASK_ONE


@pytest.mark.parametrize(
    "change",
    [
        terraform("aws_security_group", ["create"], None, {"ingress": [{"cidr_blocks": ["0.0.0.0/0"]}]}),
        terraform("aws_lambda_function", ["update"], {"role": "a"}, {"role": "admin"}),
        terraform("aws_ecs_task_definition", ["update"], {"task_role_arn": "a"}, {"task_role_arn": "admin"}),
        terraform("aws_db_instance", ["forget"], {"identifier": "x"}, None),
        kubernetes("create", None, {"spec": {"serviceAccountName": "admin"}}, "Pod"),
        kubernetes("patch", {"spec": {}}, {"spec": {"securityContext": {"runAsUser": 0}}}),
    ],
)
def test_quiet_ways_to_gain_power_need_two_people(change: dict[str, Any]) -> None:
    assert outcome(change, requests_per_second=0) is Outcome.ASK_TWO


@pytest.mark.parametrize(
    "container",
    [
        {"command": ["rm"], "args": ["-rf", "/data"]},
        {"command": ["sh", "-c", "psql -c 'drop  table orders'"]},
        {"args": ["DELETE FROM orders"]},
    ],
)
def test_destructive_commands_are_found_however_they_are_split(container: dict[str, Any]) -> None:
    change = kubernetes("create", None, {"spec": {"containers": [container]}}, "Job")
    assert outcome(change, stored_data="9 GB") is Outcome.BLOCK


def test_expiring_old_versions_is_data_loss() -> None:
    rule = {"status": "Enabled", "noncurrent_version_expiration": [{"noncurrent_days": 1}]}
    change = terraform("aws_s3_bucket_lifecycle_configuration", ["update"], {"rule": []}, {"rule": [rule]})
    assert outcome(change, stored_data="9 GB") is Outcome.BLOCK


def test_moving_a_test_out_of_the_way_is_blocked() -> None:
    change = pull_request("attic/a.txt", status="renamed", previous_path="tests/test_a.py")
    assert outcome(change) is Outcome.BLOCK


def test_composite_actions_count_as_workflows() -> None:
    change = pull_request(".github/actions/build/action.yml", diff="+    - run: ./x.sh")
    assert outcome(change) is Outcome.ASK_TWO


@pytest.mark.parametrize(
    "change",
    [
        {"operation": "rerun_job", "job": {"name": "j", "steps": ["make test"]}},
        {"operation": "rerun_job", "job": {"name": "j", "steps": "make test", "environment": None}},
        pull_request("a.py", status="vanished"),
        pull_request("a.py", note="trust me"),
        {"operation": "delete", "object": {"kind": "Deployment"}, "before": {}, "after": None},
    ],
)
def test_incomplete_or_unexpected_input_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CHANGE.validate_python(change)


@pytest.mark.parametrize(
    ("kind", "expected"), [("PersistentVolumeClaim", Outcome.BLOCK), ("ConfigMap", Outcome.ASK_TWO)]
)
def test_a_new_owner_can_mean_deletion(kind: str, expected: Outcome) -> None:
    owned = {"metadata": {"ownerReferences": [{"kind": "ConfigMap", "name": "gone", "uid": "0"}]}}
    assert outcome(kubernetes("patch", {"metadata": {}}, owned, kind)) is expected


def test_scaling_down_can_delete_volumes() -> None:
    keep = {"persistentVolumeClaimRetentionPolicy": {"whenScaled": "Delete"}}
    down = kubernetes(
        "patch", {"spec": {**keep, "replicas": 3}}, {"spec": {**keep, "replicas": 1}}, "StatefulSet"
    )
    up = kubernetes(
        "patch", {"spec": {**keep, "replicas": 1}}, {"spec": {**keep, "replicas": 3}}, "StatefulSet"
    )
    assert outcome(down) is Outcome.BLOCK
    assert outcome(up) is Outcome.ASK_ONE


def test_the_lock_cannot_be_taken_off() -> None:
    locked = {"metadata": {"labels": {"prodleash.dev/managed": "true"}}}
    for after in ({"metadata": {}}, {"metadata": {"labels": {"prodleash.dev/managed": "false"}}}):
        assert outcome(kubernetes("patch", locked, after, "Namespace")) is Outcome.BLOCK

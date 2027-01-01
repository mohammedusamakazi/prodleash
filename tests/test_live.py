"""Planning against a fake cluster: what is asked for, what is found, and what is refused."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from prodleash.impact import Environment, Outcome
from prodleash.live.api import ApiError, KubeApi, TokenFile
from prodleash.live.plan import Plan, Proposal, Refused, make_plan, merge_patch
from prodleash.live.traffic import Traffic
from prodleash.policy import decide
from prodleash.targets import Target

CORE = {"Service": "services", "ConfigMap": "configmaps", "Pod": "pods", "Namespace": "namespaces",
        "PersistentVolumeClaim": "persistentvolumeclaims", "Secret": "secrets"}  # fmt: skip
APIS = {
    "/api/v1": CORE,
    "/apis/apps/v1": {"Deployment": "deployments", "StatefulSet": "statefulsets", "DaemonSet": "daemonsets"},
    "/apis/batch/v1": {"Job": "jobs", "CronJob": "cronjobs"},
    "/apis/networking.k8s.io/v1": {"Ingress": "ingresses"},
    "/apis/example.com/v1": {"Deployment": "deployments", "Tenant": "tenants"},
}
SHOP = Target(environment=Environment.PROD, namespaces=("shop",))


def obj(kind: str, name: str, namespace: str = "shop", **body: Any) -> dict[str, Any]:
    meta = {"name": name, "uid": f"uid-{name}", "resourceVersion": "7", **body.pop("metadata", {})}
    if kind != "Namespace":
        meta["namespace"] = namespace
    return {"kind": kind, "metadata": meta, **body}


def deployment(name: str, namespace: str = "shop", **spec: Any) -> dict[str, Any]:
    template = {"metadata": {"labels": {"app": name}}, "spec": {"containers": [{"name": "c", **spec}]}}
    return obj("Deployment", name, namespace, spec={"replicas": 2, "template": template})


class Cluster:
    def __init__(self, *objects: dict[str, Any]) -> None:
        self.objects = list(objects)
        self.forbidden: set[str] = set()
        self.dry_run_status = 200
        self.writable = False  # only the executor's tests turn this on
        self.write_status = 200
        self.writes: list[tuple[str, str]] = []
        self.after_write: Callable[[], None] = lambda: None  # how the rest of the cluster reacts
        self.requests: list[httpx.Request] = []
        self.rates: dict[str, float] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        root = next((r for r in APIS if path == r or path.startswith(r + "/")), None)
        if root is None:
            return httpx.Response(404, json={"message": "no such api"})
        kinds = APIS[root]
        if path == root:
            listing = [{"name": p, "kind": k, "namespaced": k != "Namespace"} for k, p in kinds.items()]
            return httpx.Response(200, json={"resources": listing})
        parts = path.removeprefix(root + "/").split("/")
        namespace = parts[1] if parts[0] == "namespaces" and len(parts) > 2 else None
        parts = parts[2:] if namespace else parts
        kind = next(k for k, p in kinds.items() if p == parts[0])
        if kind in self.forbidden:
            return httpx.Response(403, json={"message": "forbidden"})
        found = [o for o in self.objects if o["kind"] == kind]
        if request.method == "GET" and len(parts) == 1:
            start = int(request.url.params.get("continue", 0))
            more = {"continue": str(start + 2)} if len(found) > start + 2 else {}
            return httpx.Response(200, json={"items": found[start : start + 2], "metadata": more})
        if request.method != "GET":
            if "dryRun" not in request.url.params:
                assert self.writable, "a real write was sent"
                return self._write(request, found, parts[1:], namespace)
            if self.dry_run_status != 200:
                return httpx.Response(self.dry_run_status, json={"message": "no"})
        if request.method == "POST":
            return httpx.Response(201, json=json.loads(request.content))
        for o in found:
            if (o["metadata"]["name"], o["metadata"].get("namespace")) == (parts[1], namespace):
                body = merge_patch(o, json.loads(request.content)) if request.method == "PATCH" else o
                return httpx.Response(200, json=body)
        return httpx.Response(404, json={"message": "not found"})

    def _write(
        self, request: httpx.Request, found: list[dict[str, Any]], name: list[str], namespace: str | None
    ) -> httpx.Response:
        self.writes.append((request.method, request.url.path))
        body = json.loads(request.content)
        if self.write_status != 200:
            return httpx.Response(self.write_status, json={"message": "no"})
        if request.method == "POST":
            made = {**body, "metadata": {**body["metadata"], "uid": "made", "resourceVersion": "1"}}
            self.objects.append(made)
            answer = httpx.Response(201, json=made)
            self.after_write()
            return answer
        old = next(
            o
            for o in found
            if [o["metadata"]["name"]] == name and o["metadata"].get("namespace") == namespace
        )
        exactly = body["preconditions"] if request.method == "DELETE" else body["metadata"]
        if any(old["metadata"][k] != v for k, v in exactly.items() if k in ("uid", "resourceVersion")):
            return httpx.Response(409, json={"message": "conflict"})
        self.objects.remove(old)
        if request.method == "PATCH":
            new = merge_patch(old, body)
            new["metadata"]["resourceVersion"] += "1"
            self.objects.append(new)
        answer = httpx.Response(200, json=new if request.method == "PATCH" else {})
        self.after_write()  # after the answer, because others react to the change and not before it
        return answer

    def clients(self) -> tuple[KubeApi, Traffic]:
        api = KubeApi(httpx.Client(base_url="https://kube", transport=httpx.MockTransport(self)))
        prometheus = httpx.Client(base_url="http://prom", transport=httpx.MockTransport(self.prometheus))
        return api, Traffic(prometheus)

    def prometheus(self, request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        rate = next((r for name, r in self.rates.items() if f'service="{name}"' in query), None)
        result = [] if rate is None else [{"value": [0, str(rate)]}]
        return httpx.Response(200, json={"data": {"result": result}})

    def plan(self, target: Target = SHOP, **body: Any) -> Plan:
        body = {"agent": "a", "target": "shop", "namespace": "shop", "api_version": "v1", **body}
        return make_plan(Proposal.model_validate(body), target, *self.clients())


def service(name: str, namespace: str = "shop") -> dict[str, Any]:
    return obj("Service", name, namespace, spec={"selector": {"app": name}})


@pytest.fixture
def cluster() -> Cluster:
    env = [{"name": "DB", "value": "postgres://db:5432/orders"}]
    settings = [{"configMapRef": {"name": "settings"}}]
    claims = [{"metadata": {"name": "data"}}]
    template = {"metadata": {"labels": {"app": "db"}}, "spec": {"containers": []}}
    made = Cluster(
        deployment("orders", env=env, envFrom=settings), service("orders"),
        deployment("shopper", env=[{"name": "URL", "value": "http://orders/list"}]),
        deployment("reports", "office", env=[{"name": "URL", "value": "http://orders.shop.svc/list"}]),
        deployment("lookalike", env=[{"name": "URL", "value": "http://orders-archive/list"}]),
        obj("ConfigMap", "settings", data={"LEVEL": "info"}), service("db"), obj("Namespace", "shop"),
        obj("StatefulSet", "db", spec={"template": template, "volumeClaimTemplates": claims}),
        obj("PersistentVolumeClaim", "data-db-0", status={"phase": "Bound", "capacity": {"storage": "5Gi"}}),
        obj("PersistentVolumeClaim", "never-used", status={"phase": "Pending"}),
    )  # fmt: skip
    made.rates = {"orders": 12.0}
    return made


EDIT = {
    "operation": "patch",
    "kind": "Service",
    "name": "orders",
    "patch": {"spec": {"selector": {"app": "x"}}},
}


def test_dependents_are_found_near_and_far(cluster: Cluster) -> None:
    found = set(cluster.plan(**EDIT).facts.dependents)
    assert {"Deployment/shopper", "Deployment/reports"} <= found
    assert "Deployment/lookalike" not in found


def test_a_setting_is_followed_to_the_traffic_behind_it(cluster: Cluster) -> None:
    facts = cluster.plan(
        operation="patch", kind="ConfigMap", name="settings", patch={"data": {"LEVEL": "debug"}}
    ).facts
    assert {"Deployment/orders", "Service/orders"} <= set(facts.dependents)
    assert facts.requests_per_second == 12


def test_data_on_disk_is_found_through_its_owner(cluster: Cluster) -> None:
    for body in (
        {"kind": "PersistentVolumeClaim", "name": "data-db-0"},
        {"kind": "StatefulSet", "name": "db", "api_version": "apps/v1"},
        {"kind": "Namespace", "name": "shop", "namespace": None},
    ):
        plan = cluster.plan(operation="delete", **body)
        assert "5Gi" in (plan.facts.stored_data or "")
        assert "never-used" not in (plan.facts.stored_data or "")
    empty = cluster.plan(operation="delete", kind="PersistentVolumeClaim", name="never-used")
    assert empty.facts.stored_data == "none"


def test_a_database_is_as_busy_as_what_uses_it(cluster: Cluster) -> None:
    body = {"operation": "delete", "kind": "PersistentVolumeClaim", "name": "data-db-0"}
    assert cluster.plan(**body).facts.requests_per_second == 12
    cluster.objects.append(deployment("worker", env=[{"name": "DB", "value": "db"}]))
    assert "requests_per_second" in cluster.plan(**body).facts.unknown


def test_a_missing_metric_is_unknown_not_zero(cluster: Cluster) -> None:
    cluster.rates = {}
    assert "requests_per_second" in cluster.plan(**EDIT).facts.unknown


def test_a_list_that_cannot_be_read_is_unknown(cluster: Cluster) -> None:
    cluster.forbidden = {"Deployment", "PersistentVolumeClaim"}
    plan = cluster.plan(operation="delete", kind="Namespace", name="shop", namespace=None)
    assert any("Deployment" in u for u in plan.facts.unknown)
    assert plan.facts.stored_data is None
    assert decide(plan.change, plan.facts, Environment.PROD).outcome is Outcome.BLOCK


def test_without_permission_to_dry_run_the_result_is_unknown(cluster: Cluster) -> None:
    cluster.dry_run_status = 403
    plan = cluster.plan(**EDIT)
    assert plan.change.after and plan.change.after["spec"]["selector"] == {"app": "x"}
    assert decide(plan.change, plan.facts, Environment.PROD).outcome is Outcome.ASK_TWO


def test_a_change_the_cluster_would_reject_is_refused(cluster: Cluster) -> None:
    cluster.dry_run_status = 422
    with pytest.raises(Refused, match="would not accept"):
        cluster.plan(**EDIT)


def test_a_familiar_kind_from_another_group_is_not_trusted(cluster: Cluster) -> None:
    manifest = {"apiVersion": "example.com/v1", "kind": "Deployment", "metadata": {"name": "x"}}
    plan = cluster.plan(
        operation="create", api_version="example.com/v1", kind="Deployment", name="x", manifest=manifest
    )
    assert decide(plan.change, plan.facts, Environment.PROD).outcome is Outcome.ASK_TWO


@pytest.mark.parametrize(
    "body",
    [
        {**EDIT, "namespace": "office"},
        {**EDIT, "namespace": None},
        {"operation": "delete", "kind": "Namespace", "name": "office", "namespace": None},
        {"operation": "delete", "kind": "Service", "name": "missing"},
        {"operation": "delete", "kind": "Mystery", "name": "x"},
        {"operation": "patch", "kind": "Secret", "name": "x", "patch": {}},
        {
            "operation": "create", "kind": "ConfigMap", "name": "a",
            "manifest": {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "b"}},
        },
        {
            "operation": "create", "kind": "ConfigMap", "name": "a",
            "manifest": {"apiVersion": "v1", "kind": "ConfigMap",
                         "metadata": {"name": "a", "namespace": "office"}},
        },
    ],
)  # fmt: skip
def test_proposals_outside_the_target_or_that_do_not_add_up_are_refused(
    cluster: Cluster, body: dict[str, Any]
) -> None:
    with pytest.raises(Refused):
        cluster.plan(**body)


@pytest.mark.parametrize(
    "extra",
    [{"facts": {}}, {"environment": "dev"}, {"name": "../../secrets"}, {"name": 'x"} or 1'}, {"patch": None}],
)
def test_an_agent_cannot_state_facts_or_smuggle_a_path(cluster: Cluster, extra: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        cluster.plan(**{**EDIT, **extra})
    assert not cluster.requests


def test_only_dry_runs_are_ever_sent(cluster: Cluster) -> None:
    cluster.plan(**EDIT)
    cluster.plan(operation="delete", kind="Service", name="orders")
    writes = [r for r in cluster.requests if r.method != "GET"]
    assert len(writes) == 1 and writes[0].url.params["dryRun"] == "All"


def test_the_plan_remembers_which_version_it_saw(cluster: Cluster) -> None:
    assert cluster.plan(**EDIT).live_version == "uid-orders/7"


def test_a_non_production_target_cannot_cover_the_whole_cluster() -> None:
    with pytest.raises(ValidationError):
        Target(environment=Environment.DEV, cluster_wide=True)


def test_an_unreachable_cluster_is_an_error_not_an_empty_one() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    api = KubeApi(httpx.Client(base_url="https://kube", transport=httpx.MockTransport(down)))
    with pytest.raises(ApiError, match="cannot reach"):
        list(api.list("v1", "Pod"))


def test_merge_patch_removes_with_null() -> None:
    assert merge_patch({"a": {"b": 1, "c": 2}}, {"a": {"b": None, "d": 3}}) == {"a": {"c": 2, "d": 3}}


DEV = Target(environment=Environment.DEV, namespaces=("dev",))


def create(kind: str, api_version: str, **body: Any) -> dict[str, Any]:
    manifest = {
        "apiVersion": api_version,
        "kind": kind,
        "metadata": {"name": "new", "namespace": "dev"},
        **body,
    }
    named = {"api_version": api_version, "kind": kind, "name": "new", "namespace": "dev"}
    return {"operation": "create", **named, "manifest": manifest}


def job(*command: str) -> dict[str, Any]:
    spec = {"containers": [{"name": "c", "image": "postgres:17", "command": list(command)}]}
    return create("Job", "batch/v1", spec={"template": {"spec": spec}})


@pytest.mark.parametrize(
    "address", ["db.shop", "postgres://u:p@db.shop.svc.cluster.local:5432/x", "--host=DB.shop"]
)
def test_a_dev_job_aimed_at_production_is_judged_as_production(cluster: Cluster, address: str) -> None:
    plan = cluster.plan(DEV, **job("psql", address, "-c", "drop table orders"))
    assert plan.reaches == ("Service/db in shop",)
    assert decide(plan.change, plan.facts, plan.environment).outcome is Outcome.BLOCK


def test_a_dev_job_that_stays_in_dev_is_judged_as_dev(cluster: Cluster) -> None:
    cluster.objects.append(service("db", "dev"))
    assert cluster.plan(DEV, **job("psql", "db", "-c", "select 1")).environment is Environment.DEV


def test_a_dev_service_that_production_uses_is_judged_as_production(cluster: Cluster) -> None:
    app = deployment("till", env=[{"name": "URL", "value": "http://shared.dev/"}])
    cluster.objects += [service("shared", "dev"), app]
    plan = cluster.plan(DEV, **{**EDIT, "name": "shared", "namespace": "dev"})
    assert plan.reaches == ("Deployment/till in shop",)
    assert plan.environment is Environment.PROD


@pytest.mark.parametrize(
    ("host", "expected"),
    [("muk.example", Environment.PROD), ("*.example", Environment.PROD), (None, Environment.PROD),
     ("dev.example", Environment.DEV)],
)  # fmt: skip
def test_a_dev_route_cannot_quietly_take_over_a_production_host(
    cluster: Cluster, host: str | None, expected: Environment
) -> None:
    cluster.objects.append(obj("Ingress", "front", spec={"rules": [{"host": "muk.example"}]}))
    rule = {"host": host} if host else {}
    assert (
        cluster.plan(DEV, **create("Ingress", "networking.k8s.io/v1", spec={"rules": [rule]})).environment
        is expected
    )


def test_a_service_named_only_in_arguments_is_found(cluster: Cluster) -> None:
    cluster.objects.append(deployment("byargs", args=["--url=http://orders/x"]))
    assert "Deployment/byargs" in cluster.plan(**EDIT).facts.dependents


@pytest.mark.parametrize("owner", [("Tenant", "t"), ("ReplicaSet", "till-5f6d")])
def test_traffic_is_followed_through_workloads_with_other_owners(
    cluster: Cluster, owner: tuple[str, str]
) -> None:
    pod = obj(
        "Pod", "till-1", spec={"containers": [{"envFrom": [{"configMapRef": {"name": "till"}}]}]},
        metadata={"labels": {"app": "till"}, "ownerReferences": [{"kind": owner[0], "name": owner[1]}]},
    )  # fmt: skip
    cluster.objects += [pod, service("till"), obj("ConfigMap", "till", data={})]
    cluster.rates["till"] = 9
    facts = cluster.plan(operation="patch", kind="ConfigMap", name="till", patch={"data": {"A": "b"}}).facts
    assert facts.requests_per_second == 9


@pytest.mark.parametrize("version", ["../v1", "./v1", "-/v1", "a/../v1"])
def test_the_api_version_cannot_change_the_path(cluster: Cluster, version: str) -> None:
    with pytest.raises(ValidationError):
        cluster.plan(**{**EDIT, "api_version": version})
    assert not cluster.requests


def test_a_production_address_is_found_through_a_config_map(cluster: Cluster) -> None:
    cluster.objects.append(obj("ConfigMap", "where", "dev", data={"PGHOST": "db.shop"}))
    container = {"name": "c", "image": "postgres:17", "envFrom": [{"configMapRef": {"name": "where"}}]}
    body = create("Job", "batch/v1", spec={"template": {"spec": {"containers": [container]}}})
    assert cluster.plan(DEV, **body).environment is Environment.PROD


@pytest.mark.parametrize(
    "patch",
    [
        {"status": {"phase": "x"}},
        {"status": None},
        {"metadata": {"managedFields": [{}]}},
        {"metadata": {"annotations": {"kubectl.kubernetes.io/last-applied-configuration": "{}"}}},
        {"metadata": None},
        {"metadata": {"annotations": "x"}},
    ],
)
def test_a_proposal_cannot_set_what_nobody_would_be_shown(cluster: Cluster, patch: dict[str, Any]) -> None:
    with pytest.raises(Refused, match="only the cluster"):
        cluster.plan(**{**EDIT, "patch": patch})


def test_a_replaced_token_is_used_from_the_next_request_on(tmp_path: Path) -> None:
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json={})

    token = tmp_path / "token"
    http = httpx.Client(base_url="https://k", auth=TokenFile(token), transport=httpx.MockTransport(answer))
    api = KubeApi(http)
    token.write_text("first\n")
    api._send("GET", "/x")
    token.write_text("second\n")
    api._send("GET", "/x")
    assert seen == ["Bearer first", "Bearer second"]
    token.unlink()
    with pytest.raises(ApiError, match="cannot reach"):
        api._send("GET", "/x")

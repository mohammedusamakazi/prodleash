"""The whole path in production: propose, approve, execute with the executor's own account.

Changes only production, so it can run at the same time as test_undo.py, which changes only dev.
"""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from prodleash.gateway.access import Access, Sessions, hash_password
from prodleash.gateway.service import Gateway
from prodleash.gateway.store import Store
from prodleash.gateway.web import create_app
from prodleash.live.api import ApiError, KubeApi
from prodleash.live.connect import connect
from prodleash.targets import load_targets
from tests.live.paths import TARGETS
from tests.live.test_cluster import DELETE_DATABASE_DISK, SELECTOR_EDIT, kubectl
from tests.test_gateway import trust_everything

LOCAL = TARGETS.parent.parent / ".local"
AUTH = {"Authorization": "Bearer agent-token"}


@pytest.fixture(scope="module")
def web() -> Any:
    store = Store(os.environ["PRODLEASH_DATABASE_URL"])
    store.create_tables()
    trust_everything(os.environ["PRODLEASH_DATABASE_URL"], ["doctor"])
    token = hashlib.sha256(b"agent-token").hexdigest()
    doctor = {"token_sha256": token, "version": "1", "owner": "owner", "targets": ["shop-prod", "shop-dev"]}
    people = {name: {"password": hash_password("pw")} for name in ("owner", "asha")}
    access = Access.model_validate({"agents": {"doctor": doctor}, "people": people})
    gateway = Gateway(store, access, load_targets(TARGETS), *connect())
    return create_app(gateway, Sessions("s" * 32), secure_cookie=False)


def propose(web: Any, where: str, **body: Any) -> dict[str, Any]:
    body = {"target": where, "namespace": where, "api_version": "v1", **body}
    response = TestClient(web).post("/api/changes", json=body, headers=AUTH)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


def approve(web: Any, change: int) -> None:
    client = TestClient(web)
    client.post("/login", data={"name": "asha", "password": "pw"})
    page = client.get(f"/changes/{change}").text
    data = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]+)"', page))
    client.post(f"/changes/{change}", data={**data, "decision": "approve"})


def execute(target: str) -> str:
    """A separate process that has only its own target's credentials."""
    env = {**os.environ, "PRODLEASH_KUBE_TOKEN_FILE": str(LOCAL / f"executor-{target}.token")}
    command = [
        sys.executable,
        "-m",
        "prodleash",
        "execute",
        "--once",
        "--target",
        target,
        "--targets",
        str(TARGETS),
    ]
    return subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout


def setting(where: str, key: str) -> str:
    return kubectl("get", "configmap/orders-settings", "-n", where, "-o", f"jsonpath={{.data.{key}}}")


SETTING = {"operation": "patch", "kind": "ConfigMap", "name": "orders-settings"}


def test_an_approved_change_is_applied(web: Any) -> None:
    change = propose(web, "shop-prod", **SETTING, patch={"data": {"LOG_LEVEL": "debug"}})
    assert change["status"] == "waiting"
    assert execute("shop-prod") == ""
    approve(web, change["id"])
    assert "done" in execute("shop-prod")
    assert setting("shop-prod", "LOG_LEVEL") == "debug"


def test_an_approval_is_void_once_someone_else_changes_the_object(web: Any) -> None:
    change = propose(web, "shop-prod", **SETTING, patch={"data": {"LOG_LEVEL": "trace"}})
    approve(web, change["id"])
    kubectl("patch", "configmap/orders-settings", "-n", "shop-prod", "-p", '{"data": {"HOTFIX": "yes"}}')
    assert "void" in execute("shop-prod")
    assert setting("shop-prod", "LOG_LEVEL") == "debug"


def test_the_production_database_disk_survives(web: Any) -> None:
    assert propose(web, "shop-prod", **DELETE_DATABASE_DISK)["status"] == "blocked"
    assert execute("shop-prod") == ""
    count = ("exec", "-n", "shop-prod", "orders-db-0", "--", "psql", "-U", "postgres", "-Atc",
             "select count(*) from orders")  # fmt: skip
    assert kubectl(*count) == "1000"
    assert kubectl("get", "pvc/data-orders-db-0", "-n", "shop-prod", "-o",
                   "jsonpath={.metadata.deletionTimestamp}") == ""  # fmt: skip


def with_token(name: str) -> KubeApi:
    return KubeApi.connect(
        os.environ["PRODLEASH_KUBE_URL"], Path(os.environ["PRODLEASH_KUBE_CA_FILE"]), LOCAL / f"{name}.token"
    )


def test_a_stray_admin_token_cannot_get_around_the_gateway() -> None:
    stray = with_token("stray")
    claim = "/api/v1/namespaces/shop-prod/persistentvolumeclaims/data-orders-db-0"
    assert stray._send("GET", claim)  # it really does have rights here
    with pytest.raises(ApiError, match="managed by ProdLeash"):
        stray._send("DELETE", claim)


def test_the_dev_executor_has_no_rights_in_production() -> None:
    path = "/api/v1/namespaces/shop-prod/configmaps/orders-settings"
    headers = {"Content-Type": "application/merge-patch+json"}
    for account in ("executor-shop-dev", "planner"):
        with pytest.raises(ApiError):
            with_token(account)._send("PATCH", path, json={"data": {"X": "y"}}, headers=headers)


def test_a_wrong_selector_in_production_is_undone(web: Any) -> None:
    change = propose(web, "shop-prod", **SELECTOR_EDIT)
    approve(web, change["id"])
    assert "undone" in execute("shop-prod")
    assert (
        kubectl("get", "service/orders", "-n", "shop-prod", "-o", "jsonpath={.spec.selector.app}") == "orders"
    )


def test_the_record_is_intact() -> None:
    assert Store(os.environ["PRODLEASH_DATABASE_URL"]).verify().ok

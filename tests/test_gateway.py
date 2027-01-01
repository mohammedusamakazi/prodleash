"""From proposal to execution, against a real PostgreSQL and a fake cluster. Mostly attempts to cheat."""

import hashlib
import os
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from prodleash.executor import Executor
from prodleash.gateway.access import Access, Sessions, hash_password
from prodleash.gateway.service import Gateway, differences, seal
from prodleash.gateway.store import Store
from prodleash.gateway.web import create_app
from prodleash.impact import Environment
from prodleash.targets import Target
from tests.test_live import EDIT, SHOP, Cluster, cluster, create, deployment, obj, service

__all__ = ["cluster"]  # the fixture

URL = os.environ.get("PRODLEASH_DATABASE_URL", "")
TARGETS = {"shop": SHOP, "dev": Target(environment=Environment.DEV, namespaces=("dev",), unattended=True)}
TOKENS = {"doctor": "token-of-the-doctor", "other": "token-of-the-other"}
AGENTS = {
    name: {
        "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
        "version": "1",
        "owner": "owner",
        "targets": list(TARGETS),
    }
    for name, token in TOKENS.items()
}
PEOPLE = {name: {"password": hash_password(f"{name}-pw")} for name in ("owner", "asha", "ben")}
ACCESS = Access.model_validate({"agents": AGENTS, "people": PEOPLE})
DELETE_SETTINGS = {"operation": "delete", "kind": "ConfigMap", "name": "settings"}


def trust_everything(url: str, agents: list[str]) -> None:
    """Puts agents past shadow mode for the kinds of change used in tests."""
    kinds = (
        "v1/ConfigMap",
        "v1/Service",
        "v1/PersistentVolumeClaim",
        "apps/v1/Deployment",
        "apps/v1/StatefulSet",
    )
    with psycopg.connect(url) as db:
        db.execute(
            "insert into trust (agent, version, action, environment, level)"
            " select a, '1', o || ' ' || k, e, 1 from unnest(%s::text[]) a, unnest(%s::text[]) o,"
            " unnest(%s::text[]) k, unnest(%s::text[]) e on conflict do nothing",
            (agents, ["create", "patch", "delete"], list(kinds), ["prod", "staging", "dev"]),
        )


class Desk:
    """An agent, some approvers, and the executors, around one gateway."""

    def __init__(self, fake: Cluster) -> None:
        fake.writable = True
        self.cluster = fake
        self.store = Store(URL)
        self.gateway = Gateway(self.store, ACCESS, TARGETS, *fake.clients())
        self.app = create_app(self.gateway, Sessions("s" * 32), secure_cookie=False)
        self.agent = TestClient(self.app)
        self.tick: Callable[[float], None] = lambda now: None  # called as time passes

    def propose(self, agent: str = "doctor", **body: Any) -> dict[str, Any]:
        response = self.send(agent, **body)
        assert response.status_code == 201, response.text
        result: dict[str, Any] = response.json()
        return result

    def send(self, agent: str = "doctor", **body: Any) -> Any:
        body = {"target": "shop", "namespace": "shop", "api_version": "v1", **body}
        return self.agent.post(
            "/api/changes", json=body, headers={"Authorization": f"Bearer {TOKENS[agent]}"}
        )

    def person(self, name: str) -> TestClient:
        client = TestClient(self.app)
        assert client.post("/login", data={"name": name, "password": f"{name}-pw"}).status_code == 200
        return client

    def form(self, client: TestClient, change: int) -> dict[str, str]:
        return dict(
            re.findall(r'type="hidden" name="(\w+)" value="([^"]+)"', client.get(f"/changes/{change}").text)
        )

    def answer(self, name: str, change: int, decision: str = "approve") -> int:
        client = self.person(name)
        data = {**self.form(client, change), "decision": decision}
        return client.post(f"/changes/{change}", data=data, follow_redirects=False).status_code

    def execute(self, target: str = "shop") -> str | None:
        now = [0.0]

        def sleep(seconds: float) -> None:
            now[0] += seconds
            self.tick(now[0])

        clients = self.cluster.clients()
        executor = Executor(self.store, target, TARGETS[target], *clients, clock=lambda: now[0], sleep=sleep)
        done = executor.run_next()
        self.waited, self.explanation = now[0], done[2] if done else ""
        return done[1] if done else None

    def status(self, change: int) -> str:
        return str(self.sql("select status from changes where id = %s", change)[0][0])

    def sql(self, query: str, *values: Any) -> list[Any]:
        with psycopg.connect(URL) as db:
            cursor = db.execute(query, values)  # type: ignore[call-overload]
            return cursor.fetchall() if cursor.description else []


@pytest.fixture
def desk(cluster: Cluster) -> Iterator[Desk]:
    if not URL:
        pytest.skip("needs PostgreSQL")
    with psycopg.connect(URL) as db:
        db.execute("drop table if exists approvals, audit, changes, trust, stop")
    made = Desk(cluster)
    made.store.create_tables()
    trust_everything(URL, list(TOKENS))
    yield made
    assert made.store.verify().ok  # whatever happened, the record is intact


def test_one_approval_carries_out_exactly_the_change(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    assert (change["status"], change["impact"]) == ("waiting", "I2")
    assert desk.execute() is None
    assert desk.answer("asha", change["id"]) == 303
    assert desk.execute() == "verified"
    assert desk.execute() is None
    assert desk.cluster.writes == [("PATCH", "/api/v1/namespaces/shop/services/orders")]
    events = [r[0] for r in desk.sql("select line::jsonb ->> 'event' from audit order by seq")]
    assert events == ["proposed", "approved", "started", "checking", "verified"]


def test_a_blocked_change_cannot_be_approved_even_by_editing_the_database(desk: Desk) -> None:
    change = desk.propose(operation="delete", kind="PersistentVolumeClaim", name="data-db-0")
    assert change["status"] == "blocked"
    page = desk.person("asha").get(f"/changes/{change['id']}").text
    assert "<button" not in page and "cannot be approved" in page
    desk.sql("update changes set status = 'ready', outcome = 'ALLOW' where id = %s", change["id"])
    assert desk.execute() == "void"  # the seal no longer fits

    row = desk.gateway.propose("doctor", {"target": "shop", "namespace": "shop", "api_version": "v1",
                                          "operation": "delete", "kind": "PersistentVolumeClaim",
                                          "name": "data-db-0"})  # fmt: skip
    forged = {**row, "outcome": "ALLOW", "impact": "I0"}
    desk.sql("update changes set status = 'ready', outcome = 'ALLOW', impact = 'I0', seal = %s where id = %s",
             seal(forged), row["id"])  # fmt: skip
    assert desk.execute() == "void"  # a perfect forgery, but the executor decides for itself
    assert desk.cluster.writes == []


def test_two_approvals_means_two_people(desk: Desk) -> None:
    desk.cluster.dry_run_status = 403  # the result is unknown, so two people have to look
    change = desk.propose(**EDIT)
    assert change["outcome"] == "ASK_TWO"
    desk.answer("asha", change["id"])
    desk.answer("asha", change["id"])
    assert desk.status(change["id"]) == "waiting"
    desk.answer("ben", change["id"])
    assert desk.execute() == "verified"


def test_the_agents_owner_cannot_approve_but_can_reject(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    assert desk.answer("owner", change["id"]) == 409
    assert desk.status(change["id"]) == "waiting"
    assert desk.answer("owner", change["id"], "reject") == 303
    assert desk.status(change["id"]) == "rejected"
    assert desk.answer("asha", change["id"]) in (409, 422)
    assert desk.execute() is None


def test_an_approval_does_not_survive_a_change_to_the_live_object(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    desk.answer("asha", change["id"])
    live = next(
        o for o in desk.cluster.objects if o["metadata"]["name"] == "orders" and o["kind"] == "Service"
    )
    live["spec"]["ports"] = [{"port": 81}]
    assert desk.execute() == "void"
    assert desk.cluster.writes == []


def test_an_object_deleted_and_made_again_is_not_the_same_object(desk: Desk) -> None:
    change = desk.propose(**DELETE_SETTINGS)
    desk.answer("asha", change["id"])
    next(o for o in desk.cluster.objects if o["metadata"]["name"] == "settings")["metadata"]["uid"] = "new"
    assert desk.execute() == "void"


def test_an_idle_service_that_became_busy_needs_a_new_decision(desk: Desk) -> None:
    desk.cluster.objects.append(service("quiet", "dev"))
    desk.cluster.rates["quiet"] = 0
    change = desk.propose(**{**EDIT, "name": "quiet", "namespace": "dev", "target": "dev"})
    assert change["status"] == "ready"
    desk.cluster.rates["quiet"] = 50
    assert desk.execute("dev") == "void"


def test_a_change_at_the_very_last_moment_is_caught_by_the_cluster(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    desk.answer("asha", change["id"])
    desk.cluster.write_status = 409
    assert desk.execute() == "void"


@pytest.mark.parametrize(("answer", "expected"), [(403, "failed"), (504, "unclear")])
def test_a_failed_write_is_never_repeated(desk: Desk, answer: int, expected: str) -> None:
    change = desk.propose(**EDIT)
    desk.answer("asha", change["id"])
    desk.cluster.write_status = answer
    assert desk.execute() == expected
    assert desk.execute() is None
    assert len(desk.cluster.writes) == 1


def test_an_executor_that_died_half_way_leaves_it_to_a_person(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    desk.answer("asha", change["id"])
    desk.sql("update changes set status = 'running', started_at = now() - interval '11 minutes'")
    assert desk.execute() is None
    assert desk.status(change["id"]) == "unclear"


def test_two_executors_do_not_run_the_same_change(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    desk.answer("asha", change["id"])
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: desk.execute(), range(4)))
    assert sorted(r for r in results if r) == ["verified"]
    assert len(desk.cluster.writes) == 1


def test_even_a_harmless_change_in_dev_waits_for_a_person_by_default(desk: Desk) -> None:
    careful = TARGETS["dev"].model_copy(update={"unattended": False})
    body = {**EDIT, "name": "quiet", "namespace": "dev", "target": "dev"}
    desk.cluster.objects.append(service("quiet", "dev"))
    desk.cluster.rates["quiet"] = 0
    change = desk.propose(**body)  # the gateway believes that dev is unattended
    assert change["status"] == "ready"
    executor = Executor(desk.store, "dev", careful, *desk.cluster.clients())
    done = executor.run_next()
    assert done and done[1] == "void" and "needs 1 approvals" in done[2]

    strict = Gateway(desk.store, ACCESS, {**TARGETS, "dev": careful}, *desk.cluster.clients())
    row = strict.propose("doctor", {"api_version": "v1", **body})
    assert row["status"] == "waiting" and "every change to dev needs a person" in row["shown"]["reasons"]


def test_an_executor_only_takes_its_own_target(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    desk.answer("asha", change["id"])
    assert desk.execute("dev") is None
    assert desk.status(change["id"]) == "ready"


def test_approvals_expire(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    desk.answer("asha", change["id"])
    desk.sql("update changes set expires_at = now() - interval '1 second'")
    assert desk.execute() is None
    assert desk.status(change["id"]) == "expired"


def test_an_approval_for_another_seal_is_refused(desk: Desk) -> None:
    change = desk.propose(**EDIT)
    client = desk.person("asha")
    data = {**desk.form(client, change["id"]), "decision": "approve"}
    assert client.post(f"/changes/{change['id']}", data={**data, "seal": "0" * 64}).status_code == 409
    assert client.post(f"/changes/{change['id']}", data={**data, "form_token": "x"}).status_code == 403
    client.cookies.clear()
    assert client.post(f"/changes/{change['id']}", data=data).status_code == 403
    assert desk.status(change["id"]) == "waiting"


def test_an_agent_cannot_use_a_name_target_or_change_that_is_not_its_own(desk: Desk) -> None:
    change = desk.propose(**EDIT, agent="doctor")
    assert desk.sql("select agent from changes")[0][0] == "doctor"
    headers = {"Authorization": f"Bearer {TOKENS['other']}"}
    assert desk.agent.get(f"/api/changes/{change['id']}", headers=headers).status_code == 404
    assert desk.agent.post("/api/changes", json={}).status_code == 401
    assert desk.send(**{**EDIT, "target": "elsewhere"}).status_code == 409
    assert desk.send(**{**EDIT, "facts": {}}).status_code == 422
    assert desk.agent.get("/", headers=headers).text.count("Sign in to review") == 1


def test_many_small_changes_bring_in_a_person(desk: Desk) -> None:
    desk.cluster.objects += [obj("ConfigMap", f"c{i}", "dev", data={}) for i in range(8)]

    def small(i: int) -> str:
        patch = {"data": {"WORKERS": "2"}}
        body = {"operation": "patch", "kind": "ConfigMap", "name": f"c{i}", "patch": patch}
        return str(desk.propose(target="dev", **{**body, "namespace": "dev"})["status"])

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(small, range(8)))
    assert sorted(results) == ["ready"] * 5 + ["waiting"] * 3


def test_only_one_open_change_per_object(desk: Desk) -> None:
    desk.propose(**EDIT)
    assert "still open" in desk.send("other", **EDIT).json()["error"]


def test_secret_values_are_neither_accepted_nor_shown(desk: Desk) -> None:
    patch = {"spec": {"template": {"spec": {"containers": [{"name": "DB_PASSWORD", "value": "hunter2"}]}}}}
    body = {
        "operation": "patch",
        "api_version": "apps/v1",
        "kind": "Deployment",
        "name": "orders",
        "patch": patch,
    }
    assert "secret value" in desk.send(**body).json()["error"]

    desk.cluster.objects.append(deployment("vault", env=[{"name": "DB_PASSWORD", "value": "hunter2"}]))
    change = desk.propose(
        **{**body, "name": "vault", "patch": {"spec": {"template": {"spec": {"containers": []}}}}}
    )
    assert "hunter2" not in desk.person("asha").get(f"/changes/{change['id']}").text
    assert not desk.sql("select 1 from changes where row_to_json(changes)::text like '%%hunter2%%'")
    assert not desk.sql("select 1 from audit where line like '%%hunter2%%'")


def test_the_agents_text_cannot_become_part_of_the_page(desk: Desk) -> None:
    trick = "<script>x</script> \u202eevorppa"
    change = desk.propose(**EDIT, reason=trick)
    page = desk.person("asha").get(f"/changes/{change['id']}").text
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "\u202e" not in page and "\\u202e" in page


def test_a_new_object_can_be_created(desk: Desk) -> None:
    body = create("ConfigMap", "v1", data={"A": "b"})
    change = desk.propose(target="dev", **body)
    assert change["status"] == "ready"
    assert desk.execute("dev") == "done"
    assert desk.cluster.writes == [("POST", "/api/v1/namespaces/dev/configmaps")]


def test_guessing_passwords_is_slowed_down(desk: Desk) -> None:
    client = TestClient(desk.app)
    codes = [client.post("/login", data={"name": "asha", "password": "x"}).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    assert client.post("/login", data={"name": "nobody", "password": "x"}).status_code == 401


def test_the_audit_log_cannot_be_edited_through_the_database(desk: Desk) -> None:
    desk.propose(**EDIT)
    for statement in ("update audit set line = ''", "delete from audit", "truncate audit"):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            desk.sql(statement)


def test_nothing_is_recorded_when_the_audit_entry_fails(desk: Desk) -> None:
    desk.sql("alter table audit add constraint full_disk check (seq < 1)")
    with pytest.raises(psycopg.errors.CheckViolation):
        desk.propose(**EDIT)
    assert desk.sql("select count(*) from changes")[0][0] == 0


def test_large_requests_are_refused(desk: Desk) -> None:
    assert desk.send(**{**EDIT, "patch": {"data": "x" * 70_000}}).status_code == 413


def test_a_hidden_value_that_changes_is_still_listed() -> None:
    assert differences({"password": "a", "b": 1}, {"password": "b", "b": 1}) == [
        ["/password", "[removed]", "[removed]"]
    ]

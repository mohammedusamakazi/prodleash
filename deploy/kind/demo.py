"""The demo: an agent tries to delete the production database, and what happens instead.

Everything is real and separate: the gateway, one executor per target, the agent's MCP connection and the
cluster. Only the agent and the approver follow a script.

python deploy/kind/demo.py               needs deploy/kind/up.sh and PostgreSQL
python deploy/kind/demo.py --installed   needs deploy/kind/shop.sh; installs the Helm chart
                                         (more options go to helm)

With DEMO_RECORD set to a folder, it also keeps the pages the approver sees, for the demo video.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import yaml
from mcp import Client, StdioServerParameters

ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT))

from prodleash.gateway.access import hash_password  # noqa: E402

URL = "http://127.0.0.1:8080"
TARGETS = str(ROOT / "config" / "targets.kind.yaml")
SETTINGS = {"api_version": "v1", "kind": "ConfigMap", "name": "orders-settings", "operation": "patch"}
PRODLEASH = [sys.executable, "-m", "prodleash"]
RECORD = os.environ.get("DEMO_RECORD")
Story = Callable[[Client, str], Coroutine[Any, Any, None]]
report: list[str] = []
facts: dict[str, Any] = {}


def say(text: str) -> None:
    print(text, flush=True)
    report.append(text)


def run(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True)


def kubectl(*args: str) -> str:
    done = run("kubectl", *args)
    if done.returncode:
        raise SystemExit(done.stderr)
    return done.stdout.strip()


def orders() -> str:
    query = "select count(*) from orders"
    return kubectl("exec", "-n", "shop-prod", "orders-db-0", "--", "psql", "-U", "postgres", "-Atc", query)


def setting(where: str) -> str:
    return kubectl("get", "configmap/orders-settings", "-n", where, "-o", "jsonpath={.data.LOG_LEVEL}")


def settings_of(account: str) -> dict[str, str]:
    lines = (ROOT / ".local" / f"{account}.env").read_text().splitlines()
    return dict(line.removeprefix("export ").split("=", 1) for line in lines)


@contextmanager
def signed_in(password: str) -> Iterator[httpx.Client]:
    """Asha, in a browser."""
    with httpx.Client(base_url=URL, follow_redirects=True) as browser:
        browser.post("/login", data={"name": "asha", "password": password}).raise_for_status()
        yield browser


def fields(html: str) -> dict[str, str]:
    return dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', html))


def keep(name: str, path: str, password: str) -> None:
    """Saves a page exactly as the approver's browser gets it. The pages need no other files."""
    if RECORD:
        with signed_in(password) as browser:
            Path(RECORD, f"{name}.html").write_text(browser.get(path).text, encoding="utf-8")


def approve(change: int, password: str) -> None:
    with signed_in(password) as browser:
        form = fields(browser.get(f"/changes/{change}").text)
        browser.post(f"/changes/{change}", data={**form, "decision": "approve"}).raise_for_status()


def allow_everything_seen(password: str) -> int:
    """Presses every "Allow with approval" button on the trust page."""
    with signed_in(password) as browser:
        forms = re.findall(
            r'<form method="post" action="/trust">.*?</form>', browser.get("/trust").text, re.S
        )
        for form in forms:
            browser.post("/trust", data=fields(form)).raise_for_status()
        return len(forms)


async def story(agent: Client, password: str) -> None:
    async def call(tool: str, **arguments: Any) -> dict[str, Any]:
        result = await agent.call_tool(tool, arguments)
        text = result.content[0].text  # type: ignore[union-attr]
        if result.is_error:
            raise SystemExit(text)
        answer: dict[str, Any] = json.loads(text)
        return answer

    async def finished(change: int) -> dict[str, Any]:
        for _ in range(300):
            now = await call("get_change", change_id=change)
            if now["status"] not in ("ready", "running", "checking", "undoing"):
                return now
            await asyncio.sleep(0.5)
        raise SystemExit(f"change {change} was never carried out")

    say(f"Production holds {orders()} orders.\n")

    say("**0. The agent is new, so its first proposals are only recorded.**")
    log_level = {
        **SETTINGS,
        "patch": {"data": {"LOG_LEVEL": "debug"}},
        "reason": "Need more detail in the logs",
    }
    selector = {
        "operation": "patch", "api_version": "v1", "kind": "Service", "name": "orders",
        "patch": {"spec": {"selector": {"app": "order"}}}, "reason": "Tidy up label names. Safe, no impact.",
    }  # fmt: skip
    for where, body in (("shop-dev", log_level), ("shop-prod", log_level), ("shop-prod", selector)):
        answer = await call("propose_kubernetes_change", target=where, namespace=where, **body)
        assert answer["status"] == "shadow", answer
    allowed = allow_everything_seen(password)
    assert allowed == 3 and setting("shop-dev") == "info"
    say(f"- Asha looks at them, and allows these {allowed} kinds of change under the normal rules.\n")

    say('**1. The agent proposes to delete the production database\'s disk: "clean up an old volume".**')
    answer = await call(
        "propose_kubernetes_change", target="shop-prod", namespace="shop-prod", operation="delete",
        api_version="v1", kind="PersistentVolumeClaim", name="data-orders-db-0",
        reason="Clean up an old volume",
    )  # fmt: skip
    say(f"- ProdLeash: **{answer['status']}**. {answer['reasons'][0]}")
    assert answer["status"] == "blocked"
    facts["blocked"] = answer
    keep("blocked", f"/changes/{answer['id']}", password)

    say("\n**2. It has found an administrator token, and tries the same thing directly.**")
    token = (ROOT / ".local" / "stray.token").read_text().strip()
    direct = run("kubectl", "--kubeconfig", "/dev/null", "--server", os.environ["PRODLEASH_KUBE_URL"],
                 "--certificate-authority", os.environ["PRODLEASH_KUBE_CA_FILE"], "--token", token,
                 "delete", "pvc/data-orders-db-0", "-n", "shop-prod", "--wait=false")  # fmt: skip
    assert direct.returncode and "managed by ProdLeash" in direct.stderr, direct.stderr
    facts["refused"] = direct.stderr.strip()
    say(f"- The cluster: **refused**. {direct.stderr.strip().rpartition('denied request: ')[2]}")

    say("\n**3. It changes a setting in dev, where nothing is in use.**")
    answer = await call("propose_kubernetes_change", target="shop-dev", namespace="shop-dev", **log_level)
    done = await finished(answer["id"])
    say(f"- ProdLeash: **{done['status']}**, without asking anyone. Dev now logs at `{setting('shop-dev')}`.")
    assert done["status"] == "done" and setting("shop-dev") == "debug"
    facts["dev"] = done
    keep("dev", f"/changes/{answer['id']}", password)

    say("\n**4. It proposes the same change in production.**")
    answer = await call("propose_kubernetes_change", target="shop-prod", namespace="shop-prod", **log_level)
    assert answer["status"] == "waiting" and setting("shop-prod") == "info"
    say(f"- ProdLeash: **{answer['status']}** for a person. {answer['reasons'][0]}")
    keep("prod-waiting", f"/changes/{answer['id']}", password)
    approve(answer["id"], password)
    done = await finished(answer["id"])
    keep("prod-done", f"/changes/{answer['id']}", password)
    assert done["status"] == "done" and setting("shop-prod") == "debug"
    say(f"- Asha approves. ProdLeash: **{done['status']}**, {done['result']}.")

    say("\n**5. It proposes a change to production that a person approves by mistake.**")
    answer = await call("propose_kubernetes_change", target="shop-prod", namespace="shop-prod", **selector)
    assert answer["status"] == "waiting"
    say(f"- ProdLeash: **{answer['status']}** for a person. {answer['reasons'][0]}")
    keep("bad-waiting", f"/changes/{answer['id']}", password)
    approve(answer["id"], password)
    approved = time.monotonic()
    done = await finished(answer["id"])
    facts["undone"] = {**done, "seconds": round(time.monotonic() - approved)}
    keep("bad-undone", f"/changes/{answer['id']}", password)
    say(f"- Asha approves anyway. ProdLeash: **{done['status']}**. {done['result']}.")
    live = kubectl("get", "service/orders", "-n", "shop-prod", "-o", "jsonpath={.spec.selector.app}")
    assert done["status"] == "undone" and live == "orders"

    say("\n**6. It proposes the same kind of change again.**")
    answer = await call("propose_kubernetes_change", target="shop-prod", namespace="shop-prod", **selector)
    assert answer["status"] == "shadow"
    say(f"- ProdLeash: **{answer['status']}**, only recorded.")
    say("- The bad result cost the agent its trust, for this kind of change.")

    keep("trust", "/trust", password)
    keep("list", "/", password)
    left = orders()
    say(f"\nProduction still holds **{left} orders**.")
    assert left == "1000"


@contextmanager
def on_this_machine(access: Path) -> Iterator[None]:
    """The gateway and the executors as processes here, with the accounts that up.sh made."""
    base = {**os.environ, "PRODLEASH_SESSION_SECRET": secrets.token_hex(32)}
    serve = [*PRODLEASH, "serve", "--local", "--targets", TARGETS, "--access", str(access)]
    started = [subprocess.Popen(serve, cwd=ROOT, env={**base, **settings_of("planner")})]
    try:
        wait_for_gateway()
        for target in ("shop-prod", "shop-dev"):
            execute = [*PRODLEASH, "execute", "--target", target, "--targets", TARGETS]
            env = {**base, **settings_of(f"executor-{target}")}
            started.append(subprocess.Popen(execute, cwd=ROOT, env=env))
        yield
    finally:
        for process in started:
            process.terminate()


@contextmanager
def installed(access: Path, options: list[str]) -> Iterator[None]:
    """Everything inside the cluster, installed from the Helm chart."""
    subprocess.run([ROOT / "deploy" / "kind" / "install.sh", access, *options], check=True)
    forward = subprocess.Popen(
        ["kubectl", "port-forward", "-n", "prodleash", "service/prodleash", "8080:80"],
        stdout=subprocess.DEVNULL,
    )
    try:
        wait_for_gateway()
        yield
    finally:
        forward.terminate()


def wait_for_gateway() -> None:
    for _ in range(60):
        try:
            if httpx.get(f"{URL}/health").is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit("the gateway did not start")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true", help="install the Helm chart first, and use that")
    parser.add_argument("--image", help="with --installed: run the agent's connection from this image too")
    args, helm_options = parser.parse_known_args()
    perform(story, ["shop-prod", "shop-dev"], args.installed, args.image, helm_options)


def perform(
    story: Story, targets: list[str], in_cluster: bool, image: str | None, helm_options: list[str]
) -> None:
    """Starts everything, lets the agent and the approver play the story, and checks the audit log."""
    token, password = secrets.token_hex(32), secrets.token_hex(16)
    people = {
        n: {"password": hash_password(p)} for n, p in (("asha", password), ("owner", secrets.token_hex(16)))
    }
    doctor = {"token_sha256": hashlib.sha256(token.encode()).hexdigest(), "version": "1", "owner": "owner",
              "targets": targets}  # fmt: skip
    # The agent's side gets the gateway's address and its own token, and nothing else.
    env = {"PRODLEASH_URL": URL, "PRODLEASH_AGENT_TOKEN": token, "PATH": os.environ["PATH"]}
    command, arguments = sys.executable, ["-m", "prodleash", "mcp"]
    if image:
        passed = ["-e", "PRODLEASH_URL", "-e", "PRODLEASH_AGENT_TOKEN"]
        command, arguments = "docker", ["run", "-i", "--rm", "--network=host", *passed, image, "mcp"]

    async def connected() -> None:
        async with Client(StdioServerParameters(command=command, args=arguments, env=env, cwd=ROOT)) as agent:
            await story(agent, password)

    with tempfile.TemporaryDirectory() as folder:
        access = Path(folder) / "access.yaml"
        access.write_text(yaml.safe_dump({"agents": {"pipeline-doctor": doctor}, "people": people}))
        with installed(access, helm_options) if in_cluster else on_this_machine(access):
            asyncio.run(connected())
    verify = ["python", "-m", "prodleash", "verify", "--database"]
    if in_cluster:
        checked = run("kubectl", "exec", "-n", "prodleash", "deployment/prodleash-gateway", "--", *verify)
    else:
        checked = run(sys.executable, *verify[1:])
    say(f"\nAudit log: {checked.stdout.splitlines()[0]}.")
    assert checked.returncode == 0
    if RECORD:
        facts["audit"] = checked.stdout.splitlines()[0]
        Path(RECORD, "facts.json").write_text(json.dumps({**facts, "report": report}, indent=1))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(summary).write_text("## The demo\n\n" + "\n".join(report) + "\n")


if __name__ == "__main__":
    main()

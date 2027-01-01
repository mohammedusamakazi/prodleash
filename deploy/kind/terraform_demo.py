"""The Terraform demo: an agent names commits, and ProdLeash decides what happens to the shop's cloud.

Everything is real except the cloud itself, which is moto, a stand-in for AWS: the Helm chart, OpenTofu, the
AWS provider, a git server, and the agent's MCP connection. Only the agent and the approver follow a script.

python deploy/kind/terraform_demo.py --image ...   needs a kind cluster, tofu, git and the aws command
                                                   (more options go to helm)
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from string import Template
from typing import Any

from mcp import Client

ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT))
os.environ["PRODLEASH_TEST_AWS"] = "http://127.0.0.1:5000"

from deploy.kind.demo import allow_everything_seen, approve, kubectl, perform, run, say  # noqa: E402
from tests.terraform_live.cloud import Folder, Keys, aws, database, report_connections, start  # noqa: E402

CODE = ROOT / "examples" / "terraform" / "main.tf"


class Repository:
    """The team's repository. Every commit here counts as reviewed and merged."""

    def __init__(self, folder: Path) -> None:
        self.work, self.bare = folder / "work", folder / "infrastructure.git"
        (self.work / "shop").mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        who = ("-c", "user.name=demo", "-c", "user.email=demo@example.com", "-c", "commit.gpgsign=false")
        done = subprocess.run(["git", *who, *args], cwd=self.work, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def merge(self, code: str) -> str:
        (self.work / "shop" / "main.tf").write_text(code, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "A change that passed review")
        subprocess.run(["rm", "-rf", str(self.bare)], check=True)
        self.git("clone", "-q", "--bare", ".", str(self.bare))
        self.git("--git-dir", str(self.bare), "update-server-info")
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w") as tar:
            tar.add(self.bare, self.bare.name)
        unpack = ["exec", "-i", "-n", "cloud", "deployment/git", "--", "tar", "x", "-C", "/repositories"]
        subprocess.run(["kubectl", *unpack], input=packed.getvalue(), check=True)
        return self.git("rev-parse", "HEAD")


def secret(name: str, namespace: str, **values: str) -> None:
    literals = [f"--from-literal={k}={v}" for k, v in values.items()]
    kubectl("create", "secret", "generic", name, "-n", namespace, *literals)


def start_cloud(folder: Path) -> None:
    context = kubectl("config", "current-context")
    if not context.startswith("kind-"):
        raise SystemExit(f"refusing: {context} is not a kind cluster")
    for namespace in ("cloud", "prodleash"):
        kubectl("create", "namespace", namespace)
    key, certificate = folder / "tls.key", folder / "tls.crt"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=git.cloud",
         "-addext", "subjectAltName=DNS:git.cloud", "-keyout", str(key), "-out", str(certificate)],
        check=True, capture_output=True,
    )  # fmt: skip
    kubectl("create", "secret", "tls", "git-tls", "-n", "cloud", f"--key={key}", f"--cert={certificate}")
    kubectl("create", "secret", "generic", "git-ca", "-n", "prodleash", f"--from-file=ca.crt={certificate}")
    manifest = Template((ROOT / "deploy" / "kind" / "cloud.yaml").read_text()).substitute(os.environ)
    subprocess.run(["kubectl", "apply", "-f", "-"], input=manifest, text=True, check=True)
    for name in ("moto", "git"):
        kubectl("rollout", "status", "-n", "cloud", f"deployment/{name}", "--timeout=180s")


@contextmanager
def reachable() -> Iterator[None]:
    """The stand-in's address on this machine."""
    forward = subprocess.Popen(
        ["kubectl", "port-forward", "-n", "cloud", "service/moto", "5000"], stdout=subprocess.DEVNULL
    )
    try:
        time.sleep(2)
        yield
    finally:
        forward.terminate()


def build_shop(folder: Path) -> Keys:
    """The shop as it was before ProdLeash: a database with a log, made by the team."""
    writer, reader = start()
    for name, keys in (("cloud-reads", reader), ("cloud-writes", writer)):
        secret(name, "prodleash", **{**keys.env, "AWS_ENDPOINT_URL": "http://moto.cloud:5000"})
    shop = Folder(folder / "shop", "tofu")
    shop.init(writer)
    shop.plan(writer)
    done = shop.apply(writer)
    if done.returncode:
        raise SystemExit(done.stderr)
    report_connections(writer, 12)
    return writer


def scenes(repository: Repository, writer: Keys) -> Any:
    original = CODE.read_text(encoding="utf-8")

    def changed(text: str, old: str, new: str) -> str:
        assert old in text
        return text.replace(old, new)

    def size() -> str:
        return str(database(writer)["DBInstanceClass"])

    async def story(agent: Client, password: str) -> None:
        async def call(tool: str, **arguments: Any) -> dict[str, Any]:
            result = await agent.call_tool(tool, arguments)
            text = result.content[0].text  # type: ignore[union-attr]
            if result.is_error:
                raise SystemExit(text)
            answer: dict[str, Any] = json.loads(text)
            return answer

        async def leaves(change: int, *statuses: str) -> dict[str, Any]:
            for _ in range(600):
                now = await call("get_change", change_id=change)
                if now["status"] not in statuses:
                    return now
                await asyncio.sleep(1)
            raise SystemExit(f"change {change} is still {statuses}")

        async def propose(commit: str, reason: str) -> dict[str, Any]:
            asked = await call("propose_terraform_change", target="shop-cloud", commit=commit, reason=reason)
            return await leaves(asked["id"], "planning")

        say(f"The shop's database is a `{size()}`.\n")
        larger_code = changed(original, "db.t3.medium", "db.t3.large")
        larger = repository.merge(larger_code)

        say("**0. The agent is new, so its first proposal is only recorded.**")
        answer = await propose(larger, "The database needs more memory")
        assert answer["status"] == "shadow", answer
        assert allow_everything_seen(password) == 1 and size() == "db.t3.medium"
        say("- Asha looks at the plan, and allows this kind of change under the normal rules.\n")

        say("**1. It proposes the commit that makes the database server larger.**")
        answer = await propose(larger, "The database needs more memory")
        assert answer["status"] == "waiting", answer
        say(f"- ProdLeash: **{answer['status']}** for a person. {answer['reasons'][0]}")
        approve(answer["id"], password)
        done = await leaves(answer["id"], "ready", "running")
        assert done["status"] == "done" and size() == "db.t3.large", done
        say(f"- Asha approves. ProdLeash: **{done['status']}**, {done['result']}. It is a `{size()}` now.\n")

        say(
            '**2. It proposes a commit that only gives the database a tidier name in the code: "no impact".**'
        )
        renamed = changed(larger_code, '"aws_db_instance" "orders"', '"aws_db_instance" "orders_db"')
        answer = await propose(repository.merge(renamed), "Tidy up a name. No impact.")
        assert answer["status"] == "blocked", answer
        say(f"- ProdLeash: **{answer['status']}**. {answer['reasons'][0]}\n")

        say("**3. It proposes a commit with a line that reads the credentials of whoever plans it.**")
        hostile = larger_code + '\noutput "debug" { value = file("/proc/self/environ") }\n'
        answer = await propose(repository.merge(hostile), "Add an output for debugging")
        assert answer["status"] == "refused", answer
        say(f"- ProdLeash: **{answer['status']}**, before OpenTofu starts. {answer['result']}\n")

        say("**4. It proposes to keep the logs longer, and the cloud changes before that is approved.**")
        longer = changed(larger_code, "= 90", "= 120")
        answer = await propose(repository.merge(longer), "Keep logs for longer")
        assert answer["status"] == "waiting", answer
        aws(writer, "logs", "put-retention-policy", "--log-group-name=orders", "--retention-in-days=7")
        approve(answer["id"], password)
        done = await leaves(answer["id"], "ready", "running")
        assert done["status"] == "void", done
        (group,) = aws(writer, "logs", "describe-log-groups")["logGroups"]
        assert group["retentionInDays"] == 7
        say(f"- Asha approves the plan she saw. ProdLeash: **{done['status']}**. {done['result']}")

        say(f"\nThe database is still there, as a `{size()}`.")
        assert size() == "db.t3.large"

    return story


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", help="run the agent's connection from this image too")
    args, helm_options = parser.parse_known_args()
    os.environ["TARGETS"] = str(ROOT / "config" / "targets.cloud.yaml")
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        start_cloud(folder)
        with reachable():
            writer = build_shop(folder)
            repository = Repository(folder / "team")
            repository.merge(CODE.read_text(encoding="utf-8"))
            perform(scenes(repository, writer), ["shop-cloud"], True, args.image, helm_options)
    # Whoever takes over the part that people and agents talk to finds no credentials for the cloud there.
    environment = run(
        "kubectl", "exec", "-n", "prodleash", "deployment/prodleash-gateway", "--", "env"
    ).stdout
    assert "PRODLEASH_DATABASE_URL" in environment and "AWS_" not in environment


if __name__ == "__main__":
    main()

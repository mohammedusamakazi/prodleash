"""The real sandbox container: what it can plan, and what hostile code finds if the check misses something."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from prodleash.impact import Environment, Impact, Outcome
from prodleash.targets import Target, TerraformTarget
from prodleash.terraform.code import Files
from prodleash.terraform.plan import Sandbox, SandboxFailed, make_plan
from tests.terraform_live.cloud import SHOP, URL, Folder, Keys, start

IMAGE = os.environ.get("PRODLEASH_TEST_SANDBOX", "")
pytestmark = pytest.mark.skipif(not (URL and IMAGE), reason="needs the sandbox image and a stand-in for AWS")
STATE = {
    "bucket": "state",
    "key": "shop",
    "region": "us-east-1",
    "use_path_style": "true",
    "use_lockfile": "true",
}
TARGET = Target(
    environment=Environment.PROD, terraform=TerraformTarget(repo="https://example.com/shop.git", state=STATE)
)
CODE: Files = {"main.tf": (SHOP / "main.tf").read_bytes()}


def run_sandbox(name: str, keys: Keys, folder: Path) -> Sandbox:
    """As in the chart: no way out except to the cloud, nothing writable except memory, no rights."""
    folder.mkdir(mode=0o777)
    folder.chmod(0o777)
    environment = {
        **keys.env,
        "AWS_ENDPOINT_URL": "http://moto:5000",
        "PRODLEASH_DATABASE_URL": "postgres-secret",
    }
    flags = [f for k, v in environment.items() for f in ("-e", f"{k}={v}")]
    subprocess.run(
        ["docker", "run", "-d", "--name", name, "--network=inside", "--read-only", "--cap-drop=ALL",
         "--security-opt=no-new-privileges", f"--user={os.getuid()}", "--tmpfs=/work:mode=1777",
         "-v", f"{folder}:/run/sandbox", *flags, IMAGE],
        check=True, capture_output=True,
    )  # fmt: skip
    for _ in range(50):
        if (folder / "socket").exists():
            return Sandbox(str(folder / "socket"))
        subprocess.run(["sleep", "0.2"])
    raise RuntimeError(subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr)


@pytest.fixture(scope="module")
def reader(tmp_path_factory: pytest.TempPathFactory) -> Sandbox:
    writer, reads = start()
    folder = Folder(tmp_path_factory.mktemp("first") / "shop", "tofu")
    folder.init(writer)
    folder.plan(writer)
    done = folder.apply(writer)
    assert done.returncode == 0, done.stderr
    return run_sandbox("reader", reads, tmp_path_factory.mktemp("r") / "socket")


def edited(old: str, new: str) -> Files:
    assert old.encode() in CODE["main.tf"]
    return {"main.tf": CODE["main.tf"].replace(old.encode(), new.encode())}


def test_the_same_code_changes_nothing(reader: Sandbox) -> None:
    assert not make_plan("a" * 40, TARGET, reader, lambda t, c: CODE, lock=False).changes


def test_a_larger_server(reader: Sandbox) -> None:
    code = edited("db.t3.medium", "db.t3.large")
    first, second = (make_plan("a" * 40, TARGET, reader, lambda t, c: code, lock=False) for _ in range(2))
    assert first.changes and first.decision.impact < Impact.I4 and first.decision.outcome is not Outcome.BLOCK
    assert first.change == second.change
    assert first.hash == second.hash, "the same change has the same hash"
    other = make_plan("a" * 40, TARGET, reader, lambda t, c: edited("= 90", "= 120"), lock=False)
    assert other.hash != first.hash


def test_the_harmless_rename_is_blocked(reader: Sandbox) -> None:
    code = edited('"aws_db_instance" "orders"', '"aws_db_instance" "orders_db"')
    planned = make_plan("a" * 40, TARGET, reader, lambda t, c: code, lock=False)
    assert planned.decision.impact is Impact.I4 and planned.decision.outcome is Outcome.BLOCK


def test_code_without_a_place_for_its_state_still_uses_the_right_one(reader: Sandbox) -> None:
    code = edited('  backend "s3" {} # where the state is kept comes from the ProdLeash target\n', "")
    assert not make_plan("a" * 40, TARGET, reader, lambda t, c: code, lock=False).changes


def test_the_reader_cannot_apply(reader: Sandbox) -> None:
    answer = reader.plan(edited("db.t3.medium", "db.t3.large"), STATE, lock=False)
    result = reader.apply(answer["id"])
    assert result["problem"] and result["left"] is not False


# From here on, the check before the sandbox is left out on purpose.


def test_hostile_code_cannot_bring_a_program(reader: Sandbox) -> None:
    with pytest.raises(SandboxFailed, match="external"):
        reader.plan({"main.tf": b'data "external" "x" { program = ["id"] }'}, STATE, lock=False)


def test_hostile_code_finds_no_secret_of_prodleash(reader: Sandbox) -> None:
    code = b'output "x" { value = replace(file("/proc/self/environ"), "\\u0000", " ") }'
    try:
        found = json.dumps(reader.plan({"main.tf": code}, STATE, lock=False))
    except SandboxFailed as failed:
        found = str(failed)
    assert "postgres-secret" not in found


def test_the_sandbox_reaches_nothing_but_the_cloud(reader: Sandbox) -> None:
    script = "import socket; socket.create_connection(('1.1.1.1', 443), 3)"
    done = subprocess.run(
        ["docker", "exec", "reader", "python", "-c", script], capture_output=True, text=True
    )
    assert done.returncode != 0 and ("unreachable" in done.stderr or "timed out" in done.stderr)


def test_an_old_or_unknown_plan_is_not_applied(reader: Sandbox) -> None:
    first = reader.plan(CODE, STATE, lock=False)["id"]
    reader.plan(CODE, STATE, lock=False)
    with pytest.raises(SandboxFailed, match="newest"):
        reader.apply(first)

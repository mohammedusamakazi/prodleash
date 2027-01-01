"""From a proposal to a changed cloud: a real repository, database, sandbox, OpenTofu and AWS provider."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from prodleash.terraform.executor import TerraformExecutor
from prodleash.terraform.plan import Sandbox
from prodleash.terraform.planner import Planner
from prodleash.terraform.repository import fetch
from tests.terraform_live.boxes import IMAGE, STATE, run_sandbox
from tests.terraform_live.cloud import URL, Keys, aws, start
from tests.test_terraform_code import commit, git
from tests.test_terraform_plan import CLOUD, CloudDesk, cloud, cluster

__all__ = ["cloud", "cluster"]
pytestmark = pytest.mark.skipif(not (URL and IMAGE), reason="needs the sandbox image and a stand-in for AWS")
LOGS = 'resource "aws_cloudwatch_log_group" "{0}" {{\n  name = "{0}"\n  retention_in_days = {1}\n}}\n'


class Shop:
    """A repository, a cloud, a planner that can read and an executor that can write."""

    def __init__(self, desk: CloudDesk, folder: Path, boxes: tuple[Sandbox, Sandbox], writer: Keys) -> None:
        self.desk, self.repo, self.writer, self.boxes = desk, folder / "repo", writer, boxes
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        place = CLOUD["cloud"].terraform
        assert place
        where = place.model_copy(update={"repo": f"file://{self.repo}", "state": STATE})
        self.target = CLOUD["cloud"].model_copy(update={"terraform": where})

    def write(self, *parts: str) -> str:
        provider = 'provider "aws" {\n  region = "us-east-1"\n}\n'
        (self.repo / "main.tf").write_text(provider + "".join(parts))
        return commit(self.repo)

    def approve(self, name: str) -> int:
        change = int(self.desk.ask(commit=name)["id"])
        done = Planner(self.desk.store, "cloud", self.target, self.boxes[0], fetch).run_next()
        assert done and done[1] == "waiting", done
        for person in ("asha", "ben"):
            if self.desk.status(change) == "waiting":
                self.desk.answer(person, change)
        assert self.desk.status(change) == "ready"
        return change

    def execute(self) -> tuple[str, str] | None:
        done = TerraformExecutor(self.desk.store, "cloud", self.target, self.boxes[1], fetch).run_next()
        return (done[1], done[2]) if done else None

    def logs(self) -> dict[str, int]:
        found = aws(self.writer, "logs", "describe-log-groups")["logGroups"]
        return {g["logGroupName"]: g.get("retentionInDays", 0) for g in found}


@pytest.fixture
def shop(cloud: CloudDesk, tmp_path: Path) -> Iterator[Shop]:
    writer, reader = start()
    yield Shop(
        cloud, tmp_path,
        (run_sandbox("planner", reader, tmp_path / "p"), run_sandbox("executor", writer, tmp_path / "e")),
        writer,
    )  # fmt: skip
    subprocess.run(["docker", "rm", "-f", "planner", "executor"], capture_output=True)


def test_exactly_the_approved_change_is_applied_and_nothing_else(shop: Shop) -> None:
    shop.approve(shop.write(LOGS.format("orders", 90)))
    assert shop.logs() == {}, "planning changes nothing"
    assert shop.execute() == ("done", "applied exactly as approved, and nothing is left to change")
    assert shop.logs() == {"orders": 90}

    # Somebody changes the cloud by hand between the approval and the execution.
    shop.approve(shop.write(LOGS.format("orders", 120)))
    aws(shop.writer, "logs", "put-retention-policy", "--log-group-name=orders", "--retention-in-days=7")
    done = shop.execute()
    assert done and done[0] == "void" and "cloud has changed" in done[1]
    assert shop.logs() == {"orders": 7}

    # A commit that came after the approved one is not applied with it.
    shop.approve(git(shop.repo, "rev-parse", "HEAD"))
    shop.write(LOGS.format("orders", 365))
    assert shop.execute() == ("done", "applied exactly as approved, and nothing is left to change")
    assert shop.logs() == {"orders": 120}


def test_a_change_that_fails_half_way_goes_to_a_person_and_is_not_repeated(shop: Shop) -> None:
    aws(shop.writer, "logs", "create-log-group", "--log-group-name=taken")  # not known to Terraform
    shop.approve(shop.write(LOGS.format("fresh", 90), LOGS.format("taken", 90)))
    done = shop.execute()
    assert done and done[0] == "escalated" and "only part of it" in done[1], done
    assert "fresh" in shop.logs(), "this half was applied"
    assert shop.execute() is None
    level = shop.desk.sql("select level from trust where environment = 'prod'")[0][0]
    assert level == 0, "the agent is back in shadow mode"

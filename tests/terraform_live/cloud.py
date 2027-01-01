"""A stand-in for AWS (moto) and the two tools that read Terraform code. Used only in CI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

URL = os.environ.get("PRODLEASH_TEST_AWS", "")
SHOP = Path(__file__).parents[2] / "examples" / "terraform"
READS = [
    "rds:Describe*",
    "rds:List*",
    "logs:Describe*",
    "logs:List*",
    "s3:GetObject",
    "s3:ListBucket",
    "sts:Get*",
    "cloudwatch:GetMetricStatistics",
    "monitoring:GetMetricStatistics",  # what moto calls the same permission; AWS does not know this name
]


@dataclass(frozen=True)
class Keys:
    id: str
    secret: str

    @property
    def env(self) -> dict[str, str]:
        return {
            "AWS_ACCESS_KEY_ID": self.id, "AWS_SECRET_ACCESS_KEY": self.secret,
            "AWS_REGION": "us-east-1", "AWS_ENDPOINT_URL": URL, "AWS_EC2_METADATA_DISABLED": "true",
        }  # fmt: skip


def aws(keys: Keys, *args: str) -> Any:
    env = {"PATH": os.environ["PATH"], "HOME": "/tmp", **keys.env}
    done = subprocess.run(["aws", "--output=json", *args], env=env, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr)
    return json.loads(done.stdout) if done.stdout.strip() else None


def start() -> tuple[Keys, Keys]:
    """An empty cloud with a bucket for the state, and two accounts: one that writes, one that only reads."""
    httpx.post(f"{URL}/moto-api/reset").raise_for_status()
    httpx.post(f"{URL}/moto-api/reset-auth", content=b"1000000").raise_for_status()
    root = Keys("test", "test")
    aws(root, "s3api", "create-bucket", "--bucket=state")
    made = []
    for name, actions in (("writer", ["*"]), ("reader", READS)):
        aws(root, "iam", "create-user", f"--user-name={name}")
        policy = {
            "Version": "2012-10-17",
            "Statement": [{"Effect": "Allow", "Action": actions, "Resource": "*"}],
        }
        aws(root, "iam", "put-user-policy", f"--user-name={name}", "--policy-name=p",
            f"--policy-document={json.dumps(policy)}")  # fmt: skip
        key = aws(root, "iam", "create-access-key", f"--user-name={name}")["AccessKey"]
        made.append(Keys(key["AccessKeyId"], key["SecretAccessKey"]))
    httpx.post(f"{URL}/moto-api/reset-auth", content=b"0").raise_for_status()  # from now on, rights count
    return made[0], made[1]


class Folder:
    """A copy of the shop's code, used with one of the two tools."""

    def __init__(self, path: Path, tool: str) -> None:
        self.path, self.tool = path, tool
        shutil.copytree(SHOP, path)

    def edit(self, old: str, new: str) -> None:
        file = self.path / "main.tf"
        text = file.read_text(encoding="utf-8")
        assert old in text
        file.write_text(text.replace(old, new), encoding="utf-8")

    def run(self, keys: Keys, *args: str) -> subprocess.CompletedProcess[str]:
        cache = Path("/tmp/providers") / self.tool
        cache.mkdir(parents=True, exist_ok=True)
        env = {"PATH": os.environ["PATH"], "HOME": "/tmp", "TF_PLUGIN_CACHE_DIR": str(cache), **keys.env}
        return subprocess.run([self.tool, *args], cwd=self.path, env=env, capture_output=True, text=True)

    def init(self, keys: Keys) -> None:
        place = {
            "bucket": "state",
            "key": "shop",
            "region": "us-east-1",
            "use_path_style": "true",
            "use_lockfile": "true",
        }
        done = self.run(keys, "init", "-input=false", *(f"-backend-config={k}={v}" for k, v in place.items()))
        assert done.returncode == 0, done.stderr

    def plan(self, keys: Keys, lock: bool = True) -> dict[str, list[str]]:
        """What would happen to each resource."""
        done = self.run(keys, "plan", "-input=false", "-out=plan", f"-lock={str(lock).lower()}")
        assert done.returncode == 0, done.stderr
        shown = json.loads(self.run(keys, "show", "-json", "plan").stdout)
        found = {c["address"]: c["change"]["actions"] for c in shown.get("resource_changes", [])}
        return {address: actions for address, actions in found.items() if actions != ["no-op"]}

    def apply(self, keys: Keys) -> subprocess.CompletedProcess[str]:
        return self.run(keys, "apply", "-input=false", "plan")


def report_connections(keys: Keys, number: int) -> None:
    """What AWS measures by itself, the stand-in has to be told."""
    aws(keys, "cloudwatch", "put-metric-data", "--namespace=AWS/RDS", "--metric-name=DatabaseConnections",
        "--dimensions=DBInstanceIdentifier=orders", f"--value={number}")  # fmt: skip


def database(keys: Keys) -> dict[str, Any]:
    (found,) = aws(keys, "rds", "describe-db-instances")["DBInstances"]
    return dict(found)

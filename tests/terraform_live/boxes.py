"""Starts the sandbox container as the chart does: no way out except to the cloud, and no rights."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from prodleash.terraform.plan import Sandbox
from tests.terraform_live.cloud import Keys

IMAGE = os.environ.get("PRODLEASH_TEST_SANDBOX", "")
STATE = {
    "bucket": "state",
    "key": "shop",
    "region": "us-east-1",
    "use_path_style": "true",
    "use_lockfile": "true",
}


def run_sandbox(name: str, keys: Keys, folder: Path) -> Sandbox:
    folder.mkdir()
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
        time.sleep(0.2)
    raise RuntimeError(subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr)

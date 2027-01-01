"""Runs OpenTofu in a container of its own. This one file is all of ProdLeash that the container holds.

It listens on a Unix socket, not on a network. It has the cloud credentials and nothing else: no
database password, no token for the code, no settings. It answers one request at a time.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import botocore.session  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]

WORK = Path(os.environ.get("PRODLEASH_WORK", "/work"))
PLAN_SECONDS, APPLY_SECONDS, STOP_SECONDS = 600, 2400, 60
KEPT = re.compile(r"(AWS_\w+|PATH|TF_CLI_CONFIG_FILE|SSL_CERT_FILE|HTTPS_PROXY|NO_PROXY)")
SAVED = "the.plan"
MAX_DATABASES = 10
current: tuple[str, Path] | None = None  # the newest plan, which is the only one that can be applied


class Failed(RuntimeError):
    pass


def tofu(
    folder: Path, *args: str, seconds: int = PLAN_SECONDS, fine: tuple[int, ...] = (0,)
) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if KEPT.fullmatch(k)}
    env |= {"HOME": str(WORK), "TMPDIR": str(WORK), "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    with tempfile.TemporaryFile(dir=WORK) as out, tempfile.TemporaryFile(dir=WORK) as err:
        process = subprocess.Popen(
            ["tofu", *args], cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
            start_new_session=True,
        )  # fmt: skip
        try:
            code = process.wait(seconds)
        except subprocess.TimeoutExpired:
            process.send_signal(signal.SIGINT)  # lets it finish a step, save the state and unlock it
            try:
                process.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise Failed(f"{args[0]} took longer than {seconds} seconds") from None
        out.seek(0), err.seek(0)
        text, problem = out.read().decode(errors="replace"), err.read().decode(errors="replace")
    if code not in fine:
        raise Failed(f"{args[0]} failed: {problem.strip()[:2000]}")
    return code, text


def plan(request: dict[str, Any]) -> dict[str, Any]:
    global current
    forget()
    folder = Path(tempfile.mkdtemp(dir=WORK))
    name = uuid.uuid4().hex
    current = (name, folder)
    for path, data in request["files"].items():
        place = (folder / path).resolve()
        if not place.is_relative_to(folder.resolve()):
            raise Failed("a file lies outside the folder")
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(base64.b64decode(data))
    # Without this, code that names no place for its state would be planned as if nothing existed yet.
    (folder / "zz_prodleash_override.tf").write_text('terraform {\n  backend "s3" {}\n}\n')
    state = [f"-backend-config={key}={value}" for key, value in request["state"].items()]
    tofu(folder, "init", "-input=false", "-no-color", *state)
    lock = (
        "-lock=true" if request["lock"] else "-lock=false"
    )  # a lock has to be written, so planning has none
    code, _ = tofu(
        folder, "plan", "-input=false", "-no-color", "-detailed-exitcode", lock, f"-out={SAVED}", fine=(0, 2)
    )
    _, shown = tofu(folder, "show", "-json", "-no-color", SAVED)
    found = json.loads(shown)
    return {"id": name, "changes": code == 2, "plan": found, "connections": connections(found)}


def connections(shown: dict[str, Any]) -> dict[str, int | None]:
    """The most connections each changed database had lately. None: not measured."""
    found: dict[str, int | None] = {}
    for item in shown.get("resource_changes") or []:
        before = item["change"]["before"]
        if item["type"] == "aws_db_instance" and before and item["change"]["actions"] != ["no-op"]:
            found[item["address"]] = _connections(before) if len(found) < MAX_DATABASES else None
    return found


def _connections(database: dict[str, Any]) -> int | None:
    now = datetime.now(UTC)
    try:
        client = botocore.session.get_session().create_client(
            "cloudwatch",
            region_name=database["arn"].split(":")[3],
            config=Config(connect_timeout=5, read_timeout=5, retries={"total_max_attempts": 2}),
        )
        points = client.get_metric_statistics(
            Namespace="AWS/RDS", MetricName="DatabaseConnections", Statistics=["Maximum"],
            Dimensions=[{"Name": "DBInstanceIdentifier", "Value": database["identifier"]}],
            StartTime=now - timedelta(minutes=15), EndTime=now, Period=900,
        )["Datapoints"]  # fmt: skip
        return int(max(p["Maximum"] for p in points)) if points else None
    except Exception as error:  # a missing figure must not stop the plan; it is shown as not measured
        print(f"connections not measured: {type(error).__name__}", flush=True)
        return None


def apply(request: dict[str, Any]) -> dict[str, Any]:
    if current is None or current[0] != request["id"]:
        raise Failed("this is not the newest plan")
    folder = current[1]
    problem = ""
    try:
        tofu(folder, "apply", "-input=false", "-no-color", SAVED, seconds=APPLY_SECONDS)
    except Failed as failed:
        problem = str(failed)
    left: bool | None = None  # not known
    try:
        code, _ = tofu(
            folder, "plan", "-input=false", "-no-color", "-detailed-exitcode", "-lock=false", fine=(0, 2)
        )
        left = code == 2
    except Failed as failed:
        problem = problem or str(failed)
    forget()
    return {"problem": problem, "left": left}


def forget(_: dict[str, Any] | None = None) -> dict[str, Any]:
    """Plans hold secrets in clear text, so none is kept longer than needed."""
    global current
    if current:
        shutil.rmtree(current[1], ignore_errors=True)
        current = None
    return {}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        actions = {"/plan": plan, "/apply": apply, "/forget": forget}
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status, answer = 200, actions[self.path](body)
        except Failed as failed:
            forget()
            status, answer = 422, {"error": str(failed)}
        except Exception as error:
            forget()
            status, answer = 500, {"error": type(error).__name__}
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def address_string(self) -> str:
        return "socket"

    def log_message(self, format: str, *args: Any) -> None:
        print(f"{self.command} {self.path}: {args[1] if len(args) > 1 else ''}", flush=True)


def main(path: str) -> None:
    for left in WORK.iterdir():  # from before a restart
        if left.is_dir():
            shutil.rmtree(left, ignore_errors=True)
    Path(path).unlink(missing_ok=True)
    stopping = False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    with socketserver.UnixStreamServer(path, Handler) as server:
        server.timeout = 1
        while not stopping:  # a request that has started is finished first
            server.handle_request()


if __name__ == "__main__":
    main(sys.argv[1])

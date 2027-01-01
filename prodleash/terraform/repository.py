"""Fetches one commit of a target's code with git. Only commits that are on the target's branch."""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
from pathlib import PurePosixPath

from prodleash.live.plan import Refused
from prodleash.targets import TerraformTarget
from prodleash.terraform.code import MAX_BYTES, MAX_FILES, Files

SECONDS = 120


def fetch(target: TerraformTarget, commit: str) -> Files:
    with tempfile.TemporaryDirectory() as folder:

        def git(*args: str) -> bytes:
            try:
                done = subprocess.run(
                    ["git", "--git-dir", folder, *args],
                    env=_environment(),
                    capture_output=True,
                    timeout=SECONDS,
                )
            except subprocess.TimeoutExpired:
                raise Refused("the repository did not answer in time") from None
            if done.returncode:
                last = done.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["no message"]
                raise Refused(f"the code could not be fetched: {last[0][:200]}")
            return done.stdout

        git("init", "--quiet", "--bare")
        git(
            "fetch",
            "--quiet",
            "--no-tags",
            "--",
            target.repo,
            f"refs/heads/{target.branch}:refs/heads/branch",
        )
        reached = git("rev-list", "refs/heads/branch").decode().split()
        if commit not in reached:
            raise Refused(f"commit {commit[:12]} is not on {target.branch}, so nobody has accepted it yet")
        return _files(git, commit, target.folder)


def _files(git, commit: str, folder: str) -> Files:  # type: ignore[no-untyped-def]
    root = PurePosixPath(folder)
    listed = git("ls-tree", "-r", "-l", "-z", commit, *([f"{root}/"] if folder != "." else []))
    files: Files = {}
    size = 0
    for line in filter(None, listed.decode(errors="surrogateescape").split("\0")):
        about, _, path = line.partition("\t")
        mode, _, name, length = about.split()
        if mode not in ("100644", "100755"):
            raise Refused(f"{path}: links and other repositories are not accepted")
        size += int(length)
        if size > MAX_BYTES or len(files) >= MAX_FILES:
            raise Refused("the folder is too large to check")
        files[str(PurePosixPath(path).relative_to(root))] = git("cat-file", "blob", name)
    return files


def _environment() -> dict[str, str]:
    """No settings from a user, no questions, no other protocols, and no token in the arguments."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https:file",
    }
    for name in ("SSL_CERT_FILE", "GIT_SSL_CAINFO", "HTTPS_PROXY", "NO_PROXY"):
        if name in os.environ:
            env[name] = os.environ[name]
    settings = {"safe.directory": "*", "http.followRedirects": "false"}
    if token := os.environ.get("PRODLEASH_GIT_TOKEN"):
        login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        settings["http.extraHeader"] = f"Authorization: Basic {login}"
    env["GIT_CONFIG_COUNT"] = str(len(settings))
    for n, (key, value) in enumerate(settings.items()):
        env |= {f"GIT_CONFIG_KEY_{n}": key, f"GIT_CONFIG_VALUE_{n}": value}
    return env

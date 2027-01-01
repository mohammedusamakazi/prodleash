"""Code that must be stopped before Terraform starts, and ordinary code that must not."""

import contextlib
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from prodleash.live.plan import Refused
from prodleash.targets import TerraformTarget
from prodleash.terraform.code import MAX_BYTES, check_code
from prodleash.terraform.repository import fetch

CODE = yaml.safe_load(Path(__file__).with_name("terraform_code.yaml").read_text(encoding="utf-8"))
AWS = ("hashicorp/aws",)


def files(example: dict[str, Any]) -> dict[str, bytes]:
    return {path: text.encode() for path, text in example["files"].items()}


def test_every_example_says_what_it_is() -> None:
    examples = CODE["refused"] + CODE["found_later"] + CODE["accepted"]
    assert len({e["what"] for e in examples}) == len(examples) > 50
    assert all(e.keys() == {"what", "files"} and e["files"] for e in examples)


@pytest.mark.parametrize("example", CODE["refused"] + CODE["found_later"], ids=lambda e: e["what"])
def test_an_attack_is_refused(example: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        check_code(files(example), AWS)


@pytest.mark.parametrize("example", CODE["accepted"], ids=lambda e: e["what"])
def test_ordinary_code_is_accepted(example: dict[str, Any]) -> None:
    check_code(files(example), AWS)


@pytest.mark.parametrize(
    "code",
    [
        'resource "aws_sqs_queue" "q" { dynamic = 1 }',
        'resource "aws_sqs_queue" "q" { dynamic = [1] }',
        'resource "aws_sqs_queue" { name = "q" }',
        'terraform { required_providers = "x" }',
        "terraform { required_providers = [1] }",
        "terraform { backend = 1 }",
        'terraform { backend = ["s3"] }',
        'provider = "aws"',
        "provider { region = 1 }",
        "module { source = 1 }",
        'module "m" { source = ["./m"] }',
        "data {}",
        "terraform = [1]",
    ],
)
def test_code_of_an_unexpected_form_never_stops_the_planner(code: str) -> None:
    with contextlib.suppress(Refused):  # refused, or left to OpenTofu, but no other error
        check_code({"main.tf": code.encode()}, AWS)


def test_too_much_code_is_refused() -> None:
    with pytest.raises(Refused, match="too large"):
        check_code({"main.tf": b"#" * (MAX_BYTES + 1)}, AWS)


@pytest.mark.parametrize(
    "value",
    ["(" * 3000 + "1" + ")" * 3000, '"file' + " " * 30000 + '"', '"file' + "/**/" * 8000 + '"'],
    ids=["brackets", "spaces", "comments"],
)
def test_code_cannot_keep_the_check_busy(value: str) -> None:
    start = time.monotonic()
    with contextlib.suppress(Refused):
        check_code({"main.tf": f'output "x" {{ value = {value} }}'.encode()}, AWS)
    assert time.monotonic() - start < 10


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    (path / "cloud").mkdir(parents=True)
    (path / "cloud" / "main.tf").write_text("# one\n")
    (path / "other.tf").write_text("# other\n")
    git(path, "init", "-q", "-b", "main")
    commit(path)
    return path


def git(path: Path, *args: str) -> str:
    who = ("-c", "user.name=x", "-c", "user.email=x@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", *who, *args], cwd=path, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(path: Path) -> str:
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "x")
    return git(path, "rev-parse", "HEAD")


def target(repo: Path, folder: str = "cloud") -> TerraformTarget:
    return TerraformTarget(repo=f"file://{repo}", folder=folder, state={"bucket": "b"})


def test_only_the_folder_of_the_target_is_fetched(repo: Path) -> None:
    first = git(repo, "rev-parse", "HEAD")
    (repo / "cloud" / "main.tf").write_text("# two\n")
    second = commit(repo)
    assert fetch(target(repo), first) == {"main.tf": b"# one\n"}
    assert fetch(target(repo), second) == {"main.tf": b"# two\n"}
    assert fetch(target(repo, "."), first) == {"cloud/main.tf": b"# one\n", "other.tf": b"# other\n"}


def test_a_commit_that_nobody_accepted_is_refused(repo: Path) -> None:
    git(repo, "switch", "-q", "-c", "proposal")
    (repo / "cloud" / "main.tf").write_text("# mine\n")
    mine = commit(repo)
    for name in (mine, "0" * 40):
        with pytest.raises(Refused, match="is not on main"):
            fetch(target(repo), name)


def test_links_are_refused(repo: Path) -> None:
    (repo / "cloud" / "passwd").symlink_to("/etc/passwd")
    with pytest.raises(Refused, match="links"):
        fetch(target(repo), commit(repo))


def test_a_missing_repository_is_a_refusal_not_a_crash(tmp_path: Path) -> None:
    with pytest.raises(Refused, match="could not be fetched"):
        fetch(target(tmp_path / "none"), "0" * 40)

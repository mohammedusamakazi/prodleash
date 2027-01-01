"""From a commit to the exact change: fetched, checked, planned in the sandbox, and read back."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal

import httpx
from pydantic import Field

from prodleash.change import Facts, Strict, TerraformChange
from prodleash.gateway.service import differences, plain
from prodleash.live.plan import Refused
from prodleash.policy import Decision, decide
from prodleash.redact import redact, redact_marked
from prodleash.targets import Target, TerraformTarget
from prodleash.terraform.code import DATA, Files, check_code

MAX_RESOURCES, MAX_LINES = 100, 400  # an approver has to be able to read it
LATER = "(known after apply)"
# Read-only settings that move by themselves, like a clock. With them, no two plans would ever be the same.
CLOCKS = {"aws_db_instance": "latest_restorable_time"}
Fetch = Callable[[TerraformTarget, str], Files]
WORDS = {
    ("create",): "create", ("update",): "change", ("delete",): "DELETE", ("forget",): "let go of",
    ("delete", "create"): "DELETE, then create again",
    ("create", "delete"): "create again, then DELETE the old one",
    ("create", "forget"): "create again, and let go of the old one",
}  # fmt: skip


class TerraformProposal(Strict):
    """What an agent sends. It names a commit; it cannot send code, a plan or facts."""

    agent: str = Field(min_length=1, max_length=100)
    target: str
    reason: str = Field(default="", max_length=500)
    operation: Literal["terraform"] = "terraform"
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class SandboxFailed(RuntimeError):
    """The sandbox gave no usable answer. `started` says whether an apply may have begun."""

    def __init__(self, problem: str, started: bool = False) -> None:
        super().__init__(problem)
        self.started = started


class Sandbox:
    def __init__(self, socket: str, http: httpx.Client | None = None) -> None:
        transport = httpx.HTTPTransport(uds=socket)
        self._http = http or httpx.Client(transport=transport, base_url="http://sandbox", timeout=None)

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._http.post(path, json=body)
        except httpx.ConnectError:
            raise SandboxFailed("the sandbox is not running") from None
        except httpx.HTTPError as error:
            raise SandboxFailed(
                f"the sandbox stopped answering ({type(error).__name__})", started=True
            ) from None
        try:
            answer: dict[str, Any] = response.json()
        except ValueError:
            raise SandboxFailed("the sandbox gave no answer", started=True) from None
        if not response.is_success:
            raise SandboxFailed(str(answer.get("error", "no reason given")), response.status_code >= 500)
        return answer

    def plan(self, files: Files, state: dict[str, str], lock: bool) -> dict[str, Any]:
        sent = {path: base64.b64encode(data).decode() for path, data in files.items()}
        return self._post("/plan", {"files": sent, "state": state, "lock": lock})

    def apply(self, plan_id: str) -> dict[str, Any]:
        return self._post("/apply", {"id": plan_id})

    def forget(self) -> None:
        self._post("/forget", {})


@dataclass(frozen=True)
class Planned:
    id: str  # of the saved plan inside the sandbox
    changes: bool  # False: the cloud already matches the code
    change: TerraformChange
    hash: str
    decision: Decision
    outputs: tuple[str, ...]  # the names of those that change
    connections: dict[str, int | None]  # shown to the approver; the rules do not use it


def make_plan(commit: str, target: Target, sandbox: Sandbox, fetch: Fetch, lock: bool) -> Planned:
    about = target.terraform
    assert about
    files = fetch(about, commit)
    check_code(files, about.providers)
    try:
        answer = sandbox.plan(files, about.state, lock)
    except SandboxFailed as problem:
        raise Refused(f"no plan could be made: {redact(str(problem))}") from None
    try:
        return _judged(commit, target, answer)
    except Refused:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise Refused(f"the plan has an unexpected form ({type(error).__name__})") from None


def _judged(commit: str, target: Target, answer: dict[str, Any]) -> Planned:
    change = read_plan(answer["plan"])
    # Traffic is not measured, and saying so makes every rule assume that the service is in use.
    facts = Facts(unknown=("requests_per_second",))
    outputs = answer["plan"].get("output_changes") or {}
    return Planned(
        id=answer["id"],
        changes=bool(answer["changes"]),
        change=change,
        hash=plan_hash(commit, change, outputs),
        decision=decide(change, facts, target.environment),
        outputs=tuple(sorted(k for k, v in outputs.items() if v.get("actions") != ["no-op"])),
        connections=dict(answer.get("connections") or {}),
    )


def read_plan(shown: dict[str, Any]) -> TerraformChange:
    if not str(shown.get("format_version", "")).startswith("1.") or shown.get("errored"):
        raise Refused("the plan is not complete, or has an unknown format")
    _second_look((shown.get("configuration") or {}).get("root_module") or {})
    live = [
        {k: item[k] for k in ("address", "type", "previous_address", "deposed") if k in item}
        | {"change": _without_clock(item)}
        for item in shown.get("resource_changes") or []
        if item["change"]["actions"] not in (["no-op"], ["read"])
    ]
    if any(item["change"].get("importing") for item in live):
        raise Refused("taking over existing resources is not accepted")
    for item in live:
        _check_paths(item)
    if len(live) > MAX_RESOURCES:
        raise Refused(f"the plan changes {len(live)} resources, more than a person can check; split it up")
    return TerraformChange(resource_changes=tuple(live))


def _without_clock(item: dict[str, Any]) -> dict[str, Any]:
    clock = CLOCKS.get(item["type"])
    return {
        side: {k: v for k, v in value.items() if k != clock} if isinstance(value, dict) else value
        for side, value in item["change"].items()
    }


def _check_paths(item: dict[str, Any]) -> None:
    """The provider itself reads the file named in these settings and uploads it, whatever file it is."""
    after, unknown = item["change"]["after"] or {}, item["change"].get("after_unknown") or {}
    for key in ("source", "filename", "zip_file"):
        path = after.get(key) or ""
        outside = str(path).startswith(("/", "~")) or ".." in PurePosixPath(str(path)).parts
        if unknown.get(key) or outside:
            raise Refused(f"{item['address']}: {key} has to be a file inside the folder")


def _second_look(module: dict[str, Any]) -> None:
    """Asks again what code.py asked, now of what the real tool understood."""
    for resource in module.get("resources") or []:
        if resource.get("provisioners"):
            raise Refused(f"{resource.get('address')} runs commands")
        if resource.get("mode") == "data" and resource.get("type") not in DATA:
            raise Refused(f"reading {resource.get('type')} is not accepted")
    for name, call in (module.get("module_calls") or {}).items():
        if not str(call.get("source", "")).startswith("./"):
            raise Refused(f"the module {name} is not a folder inside this one")
        _second_look(call.get("module") or {})


def plan_hash(commit: str, change: TerraformChange, outputs: dict[str, Any]) -> str:
    """Covers every value, secret ones too. Slow on purpose, so that a weak secret cannot be guessed."""
    body = json.dumps([change.model_dump(mode="json"), outputs], sort_keys=True, separators=(",", ":"))
    return hashlib.scrypt(body.encode(), salt=commit.encode(), n=2**14, r=8, p=1, dklen=32).hex()


def shown(proposal: TerraformProposal, planned: Planned, reasons: list[str]) -> dict[str, Any]:
    """What an approver sees. Values that Terraform marks as sensitive are hidden."""
    lines = [line for item in planned.change.resource_changes for line in _lines(item)]
    left_out = max(0, len(lines) - MAX_LINES)
    page: dict[str, Any] = plain(
        redact(
            {
                "operation": "terraform",
                "commit": proposal.commit,
                "facts": {},
                "reaches": [],
                "reasons": reasons,
                "agent_reason": proposal.reason,
                "resources": [
                    [WORDS[tuple(item["change"]["actions"])], item["address"]]
                    for item in planned.change.resource_changes
                ]
                + [["change", f"output.{name}"] for name in planned.outputs],
                "left_out": left_out,
                "connections": [[k, v] for k, v in planned.connections.items()],
            }
        )
    )
    page["lines"] = plain(lines[:MAX_LINES])
    return page


def _lines(item: dict[str, Any]) -> Iterator[list[str]]:
    change = item["change"]
    if change["after"] is None:  # a deletion is said in words; its settings would only hide that
        return
    before, after = change["before"] or {}, _with_later(change["after"], change.get("after_unknown"))
    hidden_before = redact_marked(before, change.get("before_sensitive"))
    hidden_after = redact_marked(after, change.get("after_sensitive"))
    for path, old, new in differences(before, after, redact(hidden_before), redact(hidden_after)):
        if new != "null" or (old and old != "null"):
            yield [f"{item['address']}{path}", old, new]


def _with_later(after: Any, unknown: Any) -> Any:
    """The values after the change, with a remark where Terraform cannot know them yet."""
    if unknown is True:
        return LATER
    if isinstance(unknown, dict):
        known = after if isinstance(after, dict) else {}
        return {k: _with_later(known.get(k), unknown.get(k)) for k in known.keys() | unknown.keys()}
    if isinstance(unknown, list) and isinstance(after, list):
        return [_with_later(v, unknown[i] if i < len(unknown) else None) for i, v in enumerate(after)]
    return after

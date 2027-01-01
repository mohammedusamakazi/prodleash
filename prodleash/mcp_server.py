"""Connects an agent to the gateway over MCP. Runs next to the agent and has no access to any system itself.

There are three tools on purpose. None runs a command, approves a change or reads a secret.
"""

from __future__ import annotations

import os
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

INSTRUCTIONS = """\
ProdLeash decides whether a change to production may happen. You propose; it reads the facts itself.
- status "blocked": do not try the same thing another way. Tell your user what was blocked and why.
- status "shadow": only recorded. You are not trusted with this kind of change yet; tell your user.
- status "planning": a Terraform change is being checked and planned, which takes minutes. Check later.
- status "refused": this code is not accepted. Tell your user why. Do not hide the same thing elsewhere.
- status "waiting": a person has to approve. Tell your user, and check later with get_change.
- status "ready": it will be carried out shortly. Check with get_change.
- status "running", "checking" or "undoing": still in progress. Check again shortly.
- status "undone": it made something worse and was taken back. Do not propose it again; tell your user.
- status "escalated" or "failed": a person has to look. Do not try to repair it yourself.
- status "void" or "expired": the approval no longer counts. Look at the current state before proposing again.
- status "unclear": it may or may not have happened. Do not repeat it; tell your user.
"""


def create_server(http: httpx.Client) -> MCPServer:
    server = MCPServer("prodleash", instructions=INSTRUCTIONS, log_level="WARNING")

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False))
    def propose_kubernetes_change(
        target: Annotated[str, Field(description="Registered target, for example shop-prod")],
        operation: Literal["create", "patch", "delete"],
        api_version: Annotated[str, Field(description="For example v1 or apps/v1")],
        kind: str,
        name: str,
        reason: Annotated[str, Field(description="Why. Shown to the approver as unverified", max_length=500)],
        namespace: str | None = None,
        patch: Annotated[dict[str, Any] | None, Field(description="JSON merge patch, for patch only")] = None,
        manifest: Annotated[dict[str, Any] | None, Field(description="Full object, for create only")] = None,
    ) -> CallToolResult:
        """Propose one change to one Kubernetes object. It happens only if the rules or a person allow it."""
        body = {
            "target": target, "operation": operation, "api_version": api_version, "kind": kind, "name": name,
            "reason": reason, "namespace": namespace, "patch": patch, "manifest": manifest,
        }  # fmt: skip
        return _call(http, "POST", "/api/changes", json=body)

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False))
    def propose_terraform_change(
        target: Annotated[str, Field(description="Registered Terraform target, for example shop-cloud")],
        commit: Annotated[str, Field(description="Full commit id, already on the target's main branch")],
        reason: Annotated[str, Field(description="Why. Shown to the approver as unverified", max_length=500)],
    ) -> CallToolResult:
        """Propose to apply one commit of Terraform code. A person approves the plan before it is applied."""
        return _call(
            http, "POST", "/api/changes", json={"target": target, "commit": commit, "reason": reason}
        )

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    def get_change(change_id: Annotated[int, Field(ge=1)]) -> CallToolResult:
        """Look up what became of a change that you proposed."""
        return _call(http, "GET", f"/api/changes/{change_id}")

    return server


def _call(http: httpx.Client, method: str, path: str, **options: Any) -> CallToolResult:
    try:
        response = http.request(method, path, **options)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _result("ProdLeash cannot be reached, so nothing was changed.", True)
    except httpx.HTTPError:
        return _result(
            "No clear answer. The proposal may have arrived, so do not send it again blindly.", True
        )
    return _result(response.text, not response.is_success)


def _result(text: str, is_error: bool) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)


def connect_to_gateway() -> httpx.Client:
    try:
        url, token = os.environ["PRODLEASH_URL"], os.environ["PRODLEASH_AGENT_TOKEN"]
    except KeyError as missing:
        raise ValueError(f"{missing.args[0]} is not set") from None
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("PRODLEASH_URL must use https, because the agent's token is sent to it")
    return httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=60)

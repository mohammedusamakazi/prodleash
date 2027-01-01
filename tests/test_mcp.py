"""The agent's side of the connection."""

import asyncio
import json
from typing import Any

import httpx
import pytest
from mcp import Client

from prodleash.mcp_server import connect_to_gateway, create_server

CHANGE = {
    "target": "shop",
    "operation": "delete",
    "api_version": "v1",
    "kind": "Service",
    "name": "a",
    "reason": "r",
}


def talk(answer: Any, tool: str | None = None, arguments: dict[str, Any] | None = None) -> Any:
    http = httpx.Client(base_url="https://gateway", transport=httpx.MockTransport(answer))

    async def conversation() -> Any:
        async with Client(create_server(http)) as client:
            return await (client.call_tool(tool, arguments) if tool else client.list_tools())

    return asyncio.run(conversation())


def test_the_agent_gets_these_tools_and_no_others() -> None:
    tools = talk(lambda request: httpx.Response(500)).tools
    assert {t.name for t in tools} == {
        "propose_kubernetes_change", "propose_terraform_change", "get_change",
    }  # fmt: skip


def test_a_proposal_reaches_the_gateway_and_the_answer_comes_back() -> None:
    seen: list[httpx.Request] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"id": 1, "status": "blocked"})

    result = talk(gateway, "propose_kubernetes_change", CHANGE)
    assert not result.is_error and "blocked" in result.content[0].text
    assert (seen[0].method, seen[0].url.path) == ("POST", "/api/changes")
    assert json.loads(seen[0].content)["name"] == "a"


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (httpx.ReadTimeout("slow"), "do not send it again"),
        (httpx.RemoteProtocolError("dropped"), "do not send it again"),
        (httpx.ReadError("reset"), "do not send it again"),
        (httpx.ConnectError("down"), "nothing was changed"),
    ],
)
def test_the_agent_is_told_the_truth_when_there_is_no_answer(failure: Exception, message: str) -> None:
    def gateway(request: httpx.Request) -> httpx.Response:
        raise failure

    result = talk(gateway, "propose_kubernetes_change", CHANGE)
    assert result.is_error and message in result.content[0].text


def test_a_refusal_is_an_error() -> None:
    result = talk(lambda r: httpx.Response(409, json={"error": "no"}), "propose_kubernetes_change", CHANGE)
    assert result.is_error


def test_a_change_number_cannot_become_another_path() -> None:
    sent: list[httpx.Request] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    for value in ("../../login", -1, "1/../2"):
        assert talk(gateway, "get_change", {"change_id": value}).is_error
    assert not sent


def test_the_token_is_only_sent_over_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRODLEASH_AGENT_TOKEN", "t")
    for url, fine in (
        ("http://gateway.example", False),
        ("https://gateway.example", True),
        ("http://127.0.0.1:8", True),
    ):
        monkeypatch.setenv("PRODLEASH_URL", url)
        if fine:
            connect_to_gateway()
        else:
            with pytest.raises(ValueError, match="https"):
                connect_to_gateway()

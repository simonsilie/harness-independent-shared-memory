from typing import Any

import pytest

from shared_memory.approval_gate.proxy import ClientReply, GatedWrite, NativeRequest, route


def call(name: Any, arguments: Any = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}}


def refusal(reply: ClientReply | NativeRequest | GatedWrite | None) -> str:
    assert isinstance(reply, ClientReply)
    result = reply.message["result"]
    assert result["isError"]
    return result["content"][0]["text"]


@pytest.mark.parametrize(
    "message",
    [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
        {"jsonrpc": "2.0", "id": "native-1", "result": {"roots": []}},
        call("bm_search"),
        call("bm_read"),
        call("bm_project", {"command": "list"}),
        call("bm_project", {"command": "recent"}),
    ],
)
@pytest.mark.parametrize("batched", [False, True])
def test_passes_through_to_native(message: dict[str, Any], batched: bool) -> None:
    assert route(message, batched=batched) == NativeRequest(message)


@pytest.mark.parametrize(
    "message",
    [
        call("bm_edit"),
        call("bm_delete"),
        call(None),
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": []},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call"},
    ],
)
def test_refuses_tools_outside_the_allow_list(message: dict[str, Any]) -> None:
    assert "not allowed" in refusal(route(message, batched=False))


@pytest.mark.parametrize("arguments", [{"command": "create"}, {}, "list"])
def test_bm_project_only_allows_list_and_recent(arguments: Any) -> None:
    assert "only allows list and recent" in refusal(route(call("bm_project", arguments), batched=False))


def test_single_write_goes_through_the_gate() -> None:
    message = call("bm_write", {"content": "x"})
    assert route(message, batched=False) == GatedWrite(message)


def test_batched_write_is_refused() -> None:
    reply = route(call("bm_write", {"content": "x"}), batched=True)
    assert "Batched bm_write" in refusal(reply)
    assert isinstance(reply, ClientReply) and reply.message["id"] == 1


def test_unknown_method_is_refused() -> None:
    reply = route({"jsonrpc": "2.0", "id": 7, "method": "tools/invoke", "params": {}}, batched=False)
    assert isinstance(reply, ClientReply)
    assert reply.message["id"] == 7
    assert reply.message["error"]["code"] == -32601


def test_unknown_method_without_id_is_dropped() -> None:
    assert route({"jsonrpc": "2.0", "method": "tools/invoke", "params": {}}, batched=False) is None

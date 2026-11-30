import asyncio
import json
from typing import Any

import pytest

from shared_memory.approval_gate import ProposalError, native
from shared_memory.approval_gate.native import Forward
from shared_memory.approval_gate.proxy import ClientReply, NativeRequest, serve, tool_response
from shared_memory.approval_gate.writes import NativeCall


def line(message: Any) -> bytes:
    return (json.dumps(message) + "\n").encode()


def call(request_id: int, name: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {"name": name, "arguments": {}}}


class FakeNative:
    """Native side of the relay: records what the gate sends and replays queued reply lines."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.received = asyncio.Event()
        self.replies: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def send(self, message: dict[str, Any]) -> None:
        self.events.append(f"send {message['id']}")
        self.sent.append(message)
        self.received.set()

    async def call_tool(self, name: str, arguments: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("the fake write handler makes no native calls")

    async def relay(self, forward: Forward | None = None) -> None:
        assert forward is not None
        while (reply := await self.replies.get()) is not None:
            await forward(reply, json.loads(reply))

    async def close(self) -> None:
        self.events.append("close")
        await self.replies.put(None)


class Session:
    def __init__(self, *messages: Any, eof: bool = True) -> None:
        self.client_in = asyncio.StreamReader()
        for message in messages:
            self.client_in.feed_data(message if isinstance(message, bytes) else line(message))
        if eof:
            self.client_in.feed_eof()
        self.native = FakeNative()
        self.output: list[dict[str, Any]] = []

    async def write_client(self, data: bytes) -> None:
        self.output.append(json.loads(data))

    def serve(self, handle) -> "asyncio.Task[int]":
        return asyncio.create_task(serve(self.client_in, self.write_client, self.native, handle, self.native.close))


async def refuse(request: dict[str, Any], _call_native: NativeCall) -> ClientReply | NativeRequest:
    return ClientReply(tool_response(request, "refused", is_error=True))


def test_tool_list_reply_only_offers_allowed_tools() -> None:
    async def scenario() -> list[dict[str, Any]]:
        session = Session({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = [{"name": "bm_read"}, {"name": "bm_edit"}]
        await session.native.replies.put(line({"jsonrpc": "2.0", "id": 1, "result": {"tools": tools}}))

        assert await session.serve(refuse) == 0
        return session.output

    output = asyncio.run(scenario())

    assert output == [{"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "bm_read"}]}}]


def test_malformed_client_line_is_dropped() -> None:
    async def scenario() -> list[dict[str, Any]]:
        session = Session(b"{not json\n", call(1, "bm_search"))

        assert await session.serve(refuse) == 0
        return session.native.sent

    sent = asyncio.run(scenario())

    assert sent == [call(1, "bm_search")]


def test_pending_write_does_not_hold_up_later_messages() -> None:
    async def scenario() -> tuple[list[str], list[str]]:
        session = Session(call(1, "bm_write"), call(2, "bm_search"))
        release = asyncio.Event()

        async def slow(request: dict[str, Any], call_native: NativeCall) -> ClientReply | NativeRequest:
            await release.wait()
            return NativeRequest(request)

        task = session.serve(slow)
        await asyncio.wait_for(session.native.received.wait(), 1)
        while_pending = list(session.native.events)
        release.set()
        assert await task == 0
        return while_pending, session.native.events

    while_pending, events = asyncio.run(scenario())

    assert while_pending == ["send 2"]
    assert events == ["send 2", "send 1", "close"]


def test_client_eof_forwards_pending_write_before_closing_native() -> None:
    async def scenario() -> list[str]:
        session = Session(call(1, "bm_write"))

        async def delayed(request: dict[str, Any], call_native: NativeCall) -> ClientReply | NativeRequest:
            await asyncio.sleep(0.01)
            return NativeRequest(request)

        assert await session.serve(delayed) == 0
        return session.native.events

    events = asyncio.run(scenario())

    assert events == ["send 1", "close"]


def test_write_that_outlasts_shutdown_fails_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native, "SHUTDOWN_TIMEOUT", 0.01)

    async def scenario() -> tuple[int, list[str]]:
        session = Session(call(1, "bm_write"))

        async def stuck(request: dict[str, Any], call_native: NativeCall) -> ClientReply | NativeRequest:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        status = await session.serve(stuck)
        return status, session.native.events

    status, events = asyncio.run(scenario())

    assert status == 1
    assert events == ["close"]


def test_native_exit_ends_the_session_and_cancels_pending_writes() -> None:
    async def scenario() -> tuple[int, bool]:
        session = Session(call(1, "bm_write"), eof=False)
        cancelled = asyncio.Event()

        async def stuck(request: dict[str, Any], call_native: NativeCall) -> ClientReply | NativeRequest:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            raise AssertionError("unreachable")

        task = session.serve(stuck)
        await asyncio.sleep(0)
        await session.native.replies.put(None)
        status = await asyncio.wait_for(task, 1)
        return status, cancelled.is_set()

    status, cancelled = asyncio.run(scenario())

    assert status == 0
    assert cancelled


def test_failed_native_shutdown_fails_the_session() -> None:
    async def scenario() -> int:
        session = Session(call(1, "bm_search"))

        async def failing_close() -> None:
            await session.native.replies.put(None)
            raise ProposalError("Native MCP server exited with status 3.")

        return await serve(session.client_in, session.write_client, session.native, refuse, failing_close)

    status = asyncio.run(scenario())

    assert status == 1

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.channel import ChannelMcpServer, ChannelServer, _resolve_node_endpoint
from sa_home_bot.proto.messages import Envelope


@pytest.fixture
def session_id():
    return "test-session-42"


@pytest.fixture
def make_event(session_id):
    def _make(**overrides):
        base = {
            "job_id": "job-001",
            "kind": protocol.MSG_STEP_DONE,
            "project": "demo",
            "epic": "",
            "profile": "",
            "text": "шаг сделан",
            "session": session_id,
            "level": protocol.LEVEL_LOW,
        }
        base.update(overrides)
        return base
    return _make


@pytest.fixture
def make_envelope(session_id):
    def _make(**overrides):
        data = {
            "job_id": "job-001",
            "kind": protocol.MSG_STEP_DONE,
            "project": "demo",
            "epic": "",
            "profile": "",
            "text": "шаг сделан",
            "session": session_id,
            "level": protocol.LEVEL_LOW,
        }
        data.update(overrides)
        return Envelope(
            type="event",
            id="test-id",
            payload={"event": "devlab_job", "data": data},
        )
    return _make


class TestCapability:
    async def test_initialize_declares_claude_channel_capability(self):
        sent: list[str] = []

        async def send(line: str, event=None) -> None:
            sent.append(line)

        channel = ChannelServer(session="test", detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)

        init_options = mcp_server._server.create_initialization_options(
            experimental_capabilities={"claude/channel": {}}
        )

        assert init_options.capabilities.experimental == {"claude/channel": {}}


class TestBusEventNotification:
    async def test_on_bus_event_sends_notification(self, make_envelope, session_id):
        notifications: list[dict] = []

        async def mock_notify(method: str, params: dict):
            notifications.append({"method": method, "params": params})

        mock_connection = MagicMock()
        mock_connection.notify = mock_notify

        async def send(line: str, event=None) -> None:
            pass

        channel = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)
        mcp_server._connection = mock_connection

        async def send_with_notification(line: str, event=None) -> None:
            evt = event or {}
            meta = {
                "job_id": evt.get("job_id", ""),
                "kind": evt.get("kind", ""),
                "level": evt.get("level", ""),
            }
            await mcp_server._send_notification(line, meta)

        channel.send = send_with_notification

        env = make_envelope()
        await mcp_server._on_bus_event(env)

        assert len(notifications) == 1
        assert notifications[0]["method"] == "notifications/claude/channel"
        assert "content" in notifications[0]["params"]
        assert "meta" in notifications[0]["params"]

    async def test_on_bus_event_filters_wrong_session(self, make_envelope, session_id):
        notifications: list[dict] = []

        async def mock_notify(method: str, params: dict):
            notifications.append({"method": method, "params": params})

        mock_connection = MagicMock()
        mock_connection.notify = mock_notify

        async def send(line: str, event=None) -> None:
            pass

        channel = ChannelServer(session="different-session", detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)
        mcp_server._connection = mock_connection

        env = make_envelope(session=session_id)
        await mcp_server._on_bus_event(env)

        assert len(notifications) == 0

    async def test_on_bus_event_filters_high_level_when_detail_low(self, make_envelope, session_id):
        notifications: list[dict] = []

        async def mock_notify(method: str, params: dict):
            notifications.append({"method": method, "params": params})

        mock_connection = MagicMock()
        mock_connection.notify = mock_notify

        async def send(line: str, event=None) -> None:
            pass

        channel = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)
        mcp_server._connection = mock_connection

        env = make_envelope(level=protocol.LEVEL_HIGH)
        await mcp_server._on_bus_event(env)

        assert len(notifications) == 0


class TestReconnection:
    async def test_bus_loop_reconnects_on_failure(self):
        connect_calls = []
        close_calls = []

        class MockProtoClient:
            def __init__(self, endpoint, token="", on_event=None):
                self.endpoint = endpoint
                self.token = token
                self.on_event = on_event

            async def connect(self):
                connect_calls.append(self.endpoint)
                if len(connect_calls) < 3:
                    raise ConnectionError("connection failed")

            async def hello(self):
                pass

            async def join(self):
                pass

            async def close(self):
                close_calls.append(True)

        async def send(line: str, event=None) -> None:
            pass

        channel = ChannelServer(session="test", detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)

        with patch("sa_home_bot.devlab.channel.ProtoClient", MockProtoClient):
            with patch("sa_home_bot.devlab.channel.RECONNECT_DELAY_S", 0.01):
                task = asyncio.create_task(mcp_server._bus_loop("./data/node.sock", "token"))

                for _ in range(20):
                    await asyncio.sleep(0.01)
                    if len(connect_calls) >= 3:
                        break

                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        assert len(connect_calls) >= 2
        assert len(close_calls) >= 2


class TestEndpointResolution:
    async def test_resolve_node_endpoint_uses_settings(self):
        with patch("sa_home_bot.devlab.channel._default_config", return_value=None):
            with patch("sa_home_bot.devlab.channel.Settings") as mock_settings:
                mock_settings_instance = MagicMock()
                mock_settings_instance.node.socket = "./data/test.sock"
                mock_settings_instance.swarm.token = "test-token"
                mock_settings.load.return_value = mock_settings_instance

                with patch("sa_home_bot.devlab.channel.resolve_endpoint") as mock_resolve:
                    mock_resolve.return_value = MagicMock(__str__=lambda self: "/resolved/path")

                    endpoint, token = _resolve_node_endpoint()

                    mock_settings.load.assert_called_once_with(None)
                    mock_resolve.assert_called_once_with("./data/test.sock", None)
                    assert token == "test-token"

    async def test_resolve_node_endpoint_env_override(self):
        with patch("sa_home_bot.devlab.channel._default_config", return_value=None):
            with patch("sa_home_bot.devlab.channel.Settings") as mock_settings:
                mock_settings_instance = MagicMock()
                mock_settings_instance.node.socket = "./data/test.sock"
                mock_settings_instance.swarm.token = "settings-token"
                mock_settings.load.return_value = mock_settings_instance

                with patch.dict("os.environ", {
                    "DEVLAB_NODE_ENDPOINT": "tcp://127.0.0.1:9999",
                    "DEVLAB_NODE_TOKEN": "env-token"
                }):
                    endpoint, token = _resolve_node_endpoint()

                    assert endpoint == "tcp://127.0.0.1:9999"
                    assert token == "env-token"


class TestHelloBeforeJoin:
    async def test_bus_loop_calls_hello_before_join(self):
        call_order = []

        class MockProtoClient:
            def __init__(self, endpoint, token="", on_event=None):
                self.endpoint = endpoint
                self.token = token
                self.on_event = on_event

            async def connect(self):
                call_order.append("connect")

            async def hello(self):
                call_order.append("hello")

            async def join(self):
                call_order.append("join")
                raise ConnectionError("stop after join")

            async def close(self):
                call_order.append("close")

        async def send(line: str, event=None) -> None:
            pass

        channel = ChannelServer(session="test", detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)

        with patch("sa_home_bot.devlab.channel.ProtoClient", MockProtoClient):
            with patch("sa_home_bot.devlab.channel.RECONNECT_DELAY_S", 0.01):
                task = asyncio.create_task(mcp_server._bus_loop("./data/node.sock", "token"))

                for _ in range(10):
                    await asyncio.sleep(0.01)
                    if "join" in call_order:
                        break

                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        assert "hello" in call_order
        assert "join" in call_order
        hello_idx = call_order.index("hello")
        join_idx = call_order.index("join")
        assert hello_idx < join_idx


class TestMetaFromEvent:
    async def test_send_uses_event_dict_for_meta(self, make_envelope, session_id):
        notifications: list[dict] = []

        async def mock_notify(method: str, params: dict):
            notifications.append({"method": method, "params": params})

        mock_connection = MagicMock()
        mock_connection.notify = mock_notify

        channel = ChannelServer(
            session=session_id,
            detail=protocol.LEVEL_LOW,
            send=lambda line, event=None: asyncio.sleep(0)
        )
        mcp_server = ChannelMcpServer(channel)
        mcp_server._connection = mock_connection

        async def send_with_meta(line: str, event=None) -> None:
            evt = event or {}
            meta = {
                "job_id": evt.get("job_id", ""),
                "kind": evt.get("kind", ""),
                "level": evt.get("level", ""),
            }
            await mcp_server._send_notification(line, meta)

        channel.send = send_with_meta

        env = make_envelope(job_id="custom-job", kind="custom-kind", level="low")
        await mcp_server._on_bus_event(env)

        assert len(notifications) == 1
        meta = notifications[0]["params"]["meta"]
        assert meta["job_id"] == "custom-job"
        assert meta["kind"] == "custom-kind"
        assert meta["level"] == "low"


class TestConnectionQueue:
    async def test_events_queued_when_no_connection(self, make_envelope, session_id):
        notifications: list[dict] = []

        async def mock_notify(method: str, params: dict):
            notifications.append({"method": method, "params": params})

        async def send(line: str, event=None) -> None:
            pass

        channel = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)

        async def send_with_notification(line: str, event=None) -> None:
            evt = event or {}
            meta = {
                "job_id": evt.get("job_id", ""),
                "kind": evt.get("kind", ""),
                "level": evt.get("level", ""),
            }
            await mcp_server._send_notification(line, meta)

        channel.send = send_with_notification

        env1 = make_envelope(job_id="job-1")
        env2 = make_envelope(job_id="job-2")
        await mcp_server._on_bus_event(env1)
        await mcp_server._on_bus_event(env2)

        assert len(notifications) == 0
        assert len(mcp_server._queue) == 2

    async def test_queue_flushed_when_connection_appears(self, make_envelope, session_id):
        notifications: list[dict] = []

        async def mock_notify(method: str, params: dict):
            notifications.append({"method": method, "params": params})

        mock_connection = MagicMock()
        mock_connection.notify = mock_notify

        async def send(line: str, event=None) -> None:
            pass

        channel = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)

        async def send_with_notification(line: str, event=None) -> None:
            evt = event or {}
            meta = {
                "job_id": evt.get("job_id", ""),
                "kind": evt.get("kind", ""),
                "level": evt.get("level", ""),
            }
            await mcp_server._send_notification(line, meta)

        channel.send = send_with_notification

        env1 = make_envelope(job_id="job-1")
        env2 = make_envelope(job_id="job-2")
        await mcp_server._on_bus_event(env1)
        await mcp_server._on_bus_event(env2)

        assert len(notifications) == 0

        mcp_server._connection = mock_connection
        await mcp_server._flush_queue()

        assert len(notifications) == 2
        assert len(mcp_server._queue) == 0

    async def test_queue_limited_to_50_events(self, make_envelope, session_id):
        async def send(line: str, event=None) -> None:
            pass

        channel = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
        mcp_server = ChannelMcpServer(channel)

        async def send_with_notification(line: str, event=None) -> None:
            evt = event or {}
            meta = {
                "job_id": evt.get("job_id", ""),
                "kind": evt.get("kind", ""),
                "level": evt.get("level", ""),
            }
            await mcp_server._send_notification(line, meta)

        channel.send = send_with_notification

        for i in range(60):
            env = make_envelope(job_id=f"job-{i}")
            await mcp_server._on_bus_event(env)

        assert len(mcp_server._queue) == 50

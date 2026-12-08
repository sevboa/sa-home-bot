
from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from sa_home_bot.config import Settings
from sa_home_bot.devlab import protocol
from sa_home_bot.proto.client import ProtoClient
from sa_home_bot.proto.endpoints import resolve_endpoint
from sa_home_bot.proto.messages import Envelope

log = logging.getLogger(__name__)

SendFn = Callable[..., Awaitable[None]]
RECONNECT_DELAY_S = 5.0
MAX_QUEUE = 50

DEFAULT_CONFIGS = ("./config.toml", "~/.config/sa-home-bot/config.toml")


def _default_config() -> str | None:
    for candidate in DEFAULT_CONFIGS:
        path = Path(candidate).expanduser()
        if path.exists():
            return str(path)
    return None


def _resolve_node_endpoint() -> tuple[str, str]:
    env_endpoint = os.environ.get("DEVLAB_NODE_ENDPOINT")
    env_token = os.environ.get("DEVLAB_NODE_TOKEN")
    config_path = _default_config()
    settings = Settings.load(config_path)
    token = env_token if env_token else settings.swarm.token
    if env_endpoint:
        from sa_home_bot.proto.endpoints import parse_endpoint
        ep = parse_endpoint(env_endpoint)
        return str(ep), token
    base = Path(config_path).resolve().parent if config_path is not None else None
    ep = resolve_endpoint(settings.node.socket, base)
    return str(ep), token


class ChannelServer:
    def __init__(self, session: str, detail: str, send: SendFn) -> None:
        self.session = session
        self.detail = detail
        self.send = send

    async def on_event(self, event: dict[str, Any]) -> bool:
        event_type = event.get("type")
        if event_type is not None and event_type != protocol.EVENT_TYPE_DEVLAB_JOB:
            return False

        if "job_id" not in event or "kind" not in event:
            return False

        if event.get("session") != self.session:
            return False

        level = event.get("level", "")
        if self.detail == protocol.LEVEL_LOW and level != protocol.LEVEL_LOW:
            return False

        line = self._format_event(event)
        try:
            await self.send(line, event)
        except TypeError:
            await self.send(line)
        return True

    def set_detail(self, level: str) -> None:
        if level not in (protocol.LEVEL_LOW, protocol.LEVEL_HIGH):
            raise ValueError(f"неверный уровень: {level}")
        self.detail = level

    def _format_event(self, data: dict[str, Any]) -> str:
        parts = [
            protocol.EVENT_TYPE_DEVLAB_JOB,
            f"job_id={data.get('job_id', '')}",
            f"kind={data.get('kind', '')}",
            f"project={data.get('project', '')}",
            f"epic={data.get('epic', '')}",
            f"profile={data.get('profile', '')}",
            f"text={data.get('text', '')}",
            f"session={data.get('session', '')}",
            f"level={data.get('level', '')}",
        ]
        return " ".join(parts)


class ChannelMcpServer:
    def __init__(self, channel: ChannelServer) -> None:
        self._channel = channel
        self._connection: Any = None
        self._queue: deque[tuple[str, dict[str, Any]]] = deque(maxlen=MAX_QUEUE)
        self._server: Server[dict[str, Any]] = Server(
            "devlab-channel",
            on_list_tools=self._handle_list_tools,
            on_call_tool=self._handle_call_tool,
        )

    def _save_connection(self, ctx: Any) -> None:
        self._connection = ctx.session._connection
        if self._connection is not None and self._queue:
            asyncio.create_task(self._flush_queue())

    async def _handle_list_tools(
        self, ctx: Any, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        self._save_connection(ctx)
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name="devlab_set_detail",
                    description="Изменить уровень детализации событий",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "level": {
                                "type": "string",
                                "enum": [protocol.LEVEL_LOW, protocol.LEVEL_HIGH],
                                "description": "Новый уровень: low или high",
                            }
                        },
                        "required": ["level"],
                    },
                )
            ]
        )

    async def _handle_call_tool(
        self, ctx: Any, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        self._save_connection(ctx)
        if params.name == "devlab_set_detail":
            args = dict(params.arguments or {})
            level = args.get("level", "")
            try:
                self._channel.set_detail(level)
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=f"уровень изменён на {level}")]
                )
            except ValueError as exc:
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=str(exc))],
                    is_error=True,
                )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=f"неизвестный инструмент: {params.name}")],
            is_error=True,
        )

    async def _send_notification(self, content: str, meta: dict[str, Any]) -> None:
        if self._connection is None:
            self._queue.append((content, meta))
            return
        await self._connection.notify(
            "notifications/claude/channel",
            {"content": content, "meta": meta},
        )

    async def _flush_queue(self) -> None:
        while self._queue and self._connection is not None:
            content, meta = self._queue.popleft()
            await self._connection.notify(
                "notifications/claude/channel",
                {"content": content, "meta": meta},
            )

    async def _on_bus_event(self, env: Envelope) -> None:
        event_type = env.payload.get("event", "")
        data = dict(env.payload.get("data", {}))
        data["type"] = event_type
        await self._channel.on_event(data)

    async def _bus_loop(self, endpoint: str, token: str) -> None:
        while True:
            client = ProtoClient(
                endpoint,
                token=token,
                on_event=self._on_bus_event,
            )
            try:
                await client.connect()
                await client.hello()
                await client.join()
            except (ConnectionError, OSError) as exc:
                log.warning("шина ноды недоступна: %s", exc)
            except Exception:
                log.exception("ошибка шины ноды")
            finally:
                await client.close()
            log.info("переподключение к шине через %s с", RECONNECT_DELAY_S)
            await asyncio.sleep(RECONNECT_DELAY_S)

    async def run(self) -> None:
        endpoint, token = _resolve_node_endpoint()

        async def send(line: str, event: dict[str, Any] | None = None) -> None:
            evt = event or {}
            meta = {
                "job_id": evt.get("job_id", ""),
                "kind": evt.get("kind", ""),
                "level": evt.get("level", ""),
            }
            await self._send_notification(line, meta)

        self._channel.send = send

        async with stdio_server() as (read_stream, write_stream):
            init_options = self._server.create_initialization_options(
                experimental_capabilities={"claude/channel": {}}
            )
            bus_task = asyncio.create_task(self._bus_loop(endpoint, token))
            try:
                await self._server.run(
                    read_stream, write_stream, init_options
                )
            finally:
                bus_task.cancel()
                try:
                    await bus_task
                except asyncio.CancelledError:
                    pass


def main() -> None:
    asyncio.run(ChannelMcpServer(ChannelServer(
        session=os.environ.get("DEVLAB_SESSION", ""),
        detail=os.environ.get("DEVLAB_DETAIL", protocol.LEVEL_LOW),
        send=lambda line, event=None: asyncio.sleep(0),
    )).run())


if __name__ == "__main__":
    main()

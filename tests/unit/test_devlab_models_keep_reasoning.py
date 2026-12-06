from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from sa_home_bot.config import DevlabModelConfig
from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.models.backends import build_backend
from sa_home_bot.devlab.models.gateway import Gateway
from sa_home_bot.devlab.models.hubclient import HubClient
from sa_home_bot.devlab.models.ledger import Ledger
from sa_home_bot.devlab.models.limits import RateWindow

SECRET = "sk-provider-secret-key"
MODEL = "free-llama"
UPSTREAM_MODEL = "meta/llama-3"
EXECUTOR_TOKEN = "dlh_executor"
AUTH = {"Authorization": f"Bearer {EXECUTOR_TOKEN}", protocol.HEADER_JOB: "job-1"}
REASONING = {"reasoning_content": "thoughts", "reasoning": "text", "reasoning_details": [1]}
MESSAGES = [
    {"role": "user", "content": "q1"},
    {"role": "assistant", "content": "a1", **REASONING},
    {"role": "user", "content": "q2"},
    {"role": "assistant", "content": "a2", **REASONING},
    {"role": "assistant", "content": "a3", **REASONING},
    {"role": "user", "content": "q3"},
]
CHAT_BODY = {"model": MODEL, "temperature": 0.5}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Provider:
    def __init__(self) -> None:
        self.received: list[dict] = []
        self.gate = asyncio.Event()
        self.status = 200

    async def chat(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.received.append(body)
        if self.status != 200:
            return web.json_response({"error": "provider says no"}, status=self.status)
        if not body.get("stream"):
            return web.json_response(
                {
                    "choices": [{"message": {"content": "hello"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }
            )
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b'data: {"choices": [{"delta": {"content": "one"}}]}\n\n')
        await self.gate.wait()
        await response.write(
            b'data: {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}\n\n'
        )
        await response.write(b"data: [DONE]\n\n")
        return response


class FakeHub:
    def __init__(self) -> None:
        self.introspect_calls = 0

    async def introspect(self, request: web.Request) -> web.Response:
        self.introspect_calls += 1
        await request.json()
        return web.json_response(
            {protocol.FIELD_NAME: "pc", protocol.FIELD_ROLE: protocol.ROLE_EXECUTOR}
        )

    async def heartbeat(self, request: web.Request) -> web.Response:
        return web.json_response({protocol.FIELD_OK: True})


@pytest.fixture
def provider():
    return Provider()


@pytest.fixture
def hub_state():
    return FakeHub()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
async def setup(tmp_path, provider, hub_state, clock):
    provider_app = web.Application()
    provider_app.router.add_post("/v1/chat/completions", provider.chat)
    hub_app = web.Application()
    hub_app.router.add_post(protocol.HTTP_INTROSPECT_PATH, hub_state.introspect)
    hub_app.router.add_post(protocol.HTTP_HEARTBEAT_PATH, hub_state.heartbeat)
    provider_server = TestServer(provider_app)
    hub_server = TestServer(hub_app)
    await provider_server.start_server()
    await hub_server.start_server()
    ledger = Ledger(tmp_path)
    await ledger.open()
    opened: list = []

    async def make(**overrides):
        spec = DevlabModelConfig(
            base_url=str(provider_server.make_url("/v1")),
            model=UPSTREAM_MODEL,
            api_key=SECRET,
            free=True,
            price_in_per_m=2.0,
            price_out_per_m=4.0,
            context=8192,
            **overrides,
        )
        backend = build_backend(MODEL, spec)
        hub = HubClient(str(hub_server.make_url("")), "dlh_gateway", clock=clock)
        windows = {MODEL: RateWindow(spec.rpm, clock=clock, sleep=clock.sleep)}
        gateway = Gateway({MODEL: backend}, ledger, hub, windows, url="http://gw.test:8721")
        client = TestClient(TestServer(gateway.build_app()))
        await client.start_server()
        opened.extend([client, backend, hub])
        return gateway, client

    yield make
    for item in reversed(opened):
        await (item.close() if hasattr(item, "close") else asyncio.sleep(0))
    await ledger.close()
    await provider_server.close()
    await hub_server.close()


def without_reasoning(message: dict) -> dict:
    return {key: value for key, value in message.items() if key not in REASONING}


@pytest.mark.parametrize(
    ("keep", "expected"),
    [
        (0, [without_reasoning(m) for m in MESSAGES]),
        (
            2,
            [
                MESSAGES[0],
                without_reasoning(MESSAGES[1]),
                MESSAGES[2],
                MESSAGES[3],
                MESSAGES[4],
                MESSAGES[5],
            ],
        ),
    ],
)
async def test_keep_reasoning_keeps_reasoning_on_last_assistant_messages(
    setup, provider, keep, expected
):
    _, client = await setup(keep_reasoning=keep)
    body = {**CHAT_BODY, "messages": MESSAGES}
    resp = await client.post(protocol.HTTP_CHAT_PATH, json=body, headers=AUTH)
    assert resp.status == 200
    sent = provider.received[0]
    assert sent["messages"] == expected
    assert sent["temperature"] == 0.5
    assert sent["model"] == UPSTREAM_MODEL


async def test_body_without_keep_reasoning_reaches_provider_unchanged(setup, provider):
    _, client = await setup()
    body = {**CHAT_BODY, "messages": MESSAGES}
    resp = await client.post(protocol.HTTP_CHAT_PATH, json=body, headers=AUTH)
    assert resp.status == 200
    assert provider.received[0] == {**body, "model": UPSTREAM_MODEL}


async def test_keep_reasoning_trims_stream_path_too(setup, provider):
    _, client = await setup(keep_reasoning=2)
    body = {**CHAT_BODY, "messages": MESSAGES, "stream": True}
    resp = await client.post(protocol.HTTP_CHAT_PATH, json=body, headers=AUTH)
    assert resp.status == 200
    assert not provider.gate.is_set()
    provider.gate.set()
    rest = await resp.content.read()
    assert b"[DONE]" in rest
    assert provider.received[0]["messages"] == [
        MESSAGES[0],
        without_reasoning(MESSAGES[1]),
        MESSAGES[2],
        MESSAGES[3],
        MESSAGES[4],
        MESSAGES[5],
    ]

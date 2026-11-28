from __future__ import annotations

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from sa_home_bot.devlab import protocol as S
from sa_home_bot.devlab.agent.model import GatewayChat
from sa_home_bot.devlab.executor.routing import FailoverChat
from sa_home_bot.llm.strata_switch import SILENCE_CODE
from tests.unit import test_devlab_active_time as active_time
from tests.unit.support.fakes import StaticCatalog
from tests.unit.test_devlab_agent import reply_body
from tests.unit.test_devlab_agent_spend import MESSAGES, entry_at, noop_sleep

CLIENT = active_time.CLIENT
EXECUTOR = active_time.EXECUTOR
MODEL = active_time.MODEL
PROJECT = active_time.PROJECT
active = active_time.active
clock = active_time.clock
store = active_time.store


def running_job(queue):
    async def job():
        task = await queue.submit(CLIENT, PROJECT, MODEL, "# цель\nсделать", 0)
        await queue.claim(EXECUTOR, [MODEL])
        return task

    return job()


async def test_active_counter_stands_through_model_wait(store, clock):
    queue = store.queue
    job = await running_job(queue)
    clock.advance(60)
    assert await active(queue, job.id) == 60
    await queue.note_live({job.id: {S.FIELD_PHASE: S.PHASE_MODEL_WAIT}})
    clock.advance(500)
    assert await active(queue, job.id) == 60
    await queue.note_live({job.id: {S.FIELD_PHASE: S.PHASE_FINISH_TESTS}})
    clock.advance(100)
    assert await active(queue, job.id) == 160


async def test_live_without_phase_resumes_counter(store, clock):
    queue = store.queue
    job = await running_job(queue)
    clock.advance(30)
    await queue.note_live({job.id: {S.FIELD_PHASE: S.PHASE_MODEL_WAIT}})
    clock.advance(400)
    assert await active(queue, job.id) == 30
    await queue.note_live({job.id: {S.FIELD_SEGMENT_TOKENS: 12}})
    clock.advance(50)
    assert await active(queue, job.id) == 80


async def test_owner_wait_counts_as_before(store, clock):
    queue = store.queue
    job = await running_job(queue)
    clock.advance(40)
    assert await active(queue, job.id) == 40
    await queue.post_from_executor(job.id, S.MSG_QUESTION, {S.PAYLOAD_TEXT: "?"})
    clock.advance(500)
    assert await active(queue, job.id) == 40
    await queue.post_from_client(CLIENT, job.id, S.MSG_ANSWER, {S.PAYLOAD_TEXT: "да"})
    clock.advance(30)
    assert await active(queue, job.id) == 70


def silence_then_reply_server() -> TestServer:
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return web.json_response({"error": "тишина", "code": SILENCE_CODE}, status=503)
        return web.json_response(reply_body("ок"))

    app = web.Application()
    app.router.add_post(S.HTTP_CHAT_PATH, handler)
    return TestServer(app)


async def test_failover_signals_wait_on_silence_and_after_reply():
    server = silence_then_reply_server()
    await server.start_server()
    session = aiohttp.ClientSession()
    waits: list[bool] = []
    try:
        chat = FailoverChat(
            StaticCatalog(entry_at(server, "a")),
            lambda entry: GatewayChat(entry.url, "tok", "m", "job", session=session),
            "m",
            rounds=2,
            silence_wait_s=60.0,
            sleep=noop_sleep,
            on_wait=waits.append,
        )
        reply = await chat.complete(MESSAGES, [])
    finally:
        await session.close()
        await server.close()

    assert reply.content == "ок"
    assert waits == [True, False]


async def test_failover_waits_and_answers_without_callback():
    server = silence_then_reply_server()
    await server.start_server()
    session = aiohttp.ClientSession()
    try:
        chat = FailoverChat(
            StaticCatalog(entry_at(server, "a")),
            lambda entry: GatewayChat(entry.url, "tok", "m", "job", session=session),
            "m",
            rounds=2,
            silence_wait_s=60.0,
            sleep=noop_sleep,
        )
        reply = await chat.complete(MESSAGES, [])
    finally:
        await session.close()
        await server.close()

    assert reply.content == "ок"


@pytest.mark.parametrize("live", [{}, None, "джигда", 5])
async def test_note_live_ignores_non_phase_entries(store, clock, live):
    queue = store.queue
    job = await running_job(queue)
    clock.advance(40)
    await queue.note_live({job.id: live})
    clock.advance(60)
    assert await active(queue, job.id) == 100

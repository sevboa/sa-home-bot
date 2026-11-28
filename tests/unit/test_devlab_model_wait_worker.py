from __future__ import annotations

import asyncio
import json

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.agent.model import GatewayChat
from sa_home_bot.devlab.executor.routing import CatalogEntry, FailoverChat
from sa_home_bot.llm.strata_switch import SILENCE_CODE
from tests.unit import test_devlab_executor as executor_tests
from tests.unit.support.fakes import ScriptedChatModel, StaticCatalog
from tests.unit.test_devlab_agent import reply_body
from tests.unit.test_devlab_agent_worker import make_worker, submit

env = executor_tests.env
MODEL = "flint"
WRITE = {"path": "out.txt", "content": "done\n"}


def silence_then_write_server() -> TestServer:
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return web.json_response({"error": "тишина", "code": SILENCE_CODE}, status=503)
        name = "write_file" if calls == 2 else "finish"
        args = WRITE if calls == 2 else {"summary": "сделано"}
        call = {
            "id": f"c{calls}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        return web.json_response(reply_body("", [call]))

    app = web.Application()
    app.router.add_post(protocol.HTTP_CHAT_PATH, handler)
    return TestServer(app)


async def test_agent_worker_signals_model_wait_to_hub(env):
    job_id = await submit(env)
    server = silence_then_write_server()
    await server.start_server()
    session = aiohttp.ClientSession()
    release = asyncio.Event()
    entered = asyncio.Event()
    left = asyncio.Event()
    running = None
    try:

        def factory(model_name, job_id, style="cb_v3", reminder=None, on_wait=None):
            def wrapped(active):
                if on_wait is not None:
                    on_wait(active)
                (entered if active else left).set()

            return FailoverChat(
                StaticCatalog(
                    CatalogEntry(
                        model_name, "gw", str(server.make_url("")).rstrip("/"), remote=False
                    )
                ),
                lambda entry: GatewayChat(entry.url, "tok", model_name, job_id, session=session),
                model_name,
                sleep=lambda seconds: release.wait(),
                on_wait=wrapped,
            )

        worker = make_worker(env, ScriptedChatModel(), factory=factory)
        running = asyncio.create_task(worker.claim_once())
        await entered.wait()

        await worker.beat()
        views = await env.store.queue.live_views([job_id])
        assert views[job_id][protocol.FIELD_PHASE] == protocol.PHASE_MODEL_WAIT

        release.set()
        await left.wait()
        await worker.beat()
        views = await env.store.queue.live_views([job_id])
        assert protocol.FIELD_PHASE not in views[job_id]

        assert await running
        assert await env.status(job_id) == protocol.STATUS_DONE
    finally:
        await session.close()
        await server.close()
        if running is not None:
            running.cancel()

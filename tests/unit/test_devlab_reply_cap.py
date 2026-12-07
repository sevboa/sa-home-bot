from __future__ import annotations

from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer

from sa_home_bot.config import DevlabConfig
from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import AgentLimits, AgentLoop
from sa_home_bot.devlab.agent.model import GatewayChat, parse_reply
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_FINISH, ToolBox
from sa_home_bot.devlab.executor.app import agent_limits
from tests.unit.support.fakes import ScriptedChatModel, tool_reply

CAP = 4096


def _chat_response(content: str, finish_reason: str = "stop") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20},
    }


async def _run_gateway(handler, **chat_kwargs):
    app = web.Application()
    app.router.add_post(protocol.HTTP_CHAT_PATH, handler)
    server = TestServer(app)
    await server.start_server()
    chat = GatewayChat(
        str(server.make_url("")), "tok", "m", "job-1", **chat_kwargs
    )
    return server, chat


class TestGatewayChatMaxTokens:
    async def test_complete_with_extra_max_tokens_sends_in_body(self):
        seen: dict[str, Any] = {}

        async def handler(request):
            seen["body"] = await request.json()
            return web.json_response(_chat_response("ok"))

        server, chat = await _run_gateway(handler)
        try:
            await chat.complete(
                [{"role": "user", "content": "hi"}],
                [],
                extra={"max_tokens": CAP},
            )
        finally:
            await chat.close()
            await server.close()

        assert seen["body"]["max_tokens"] == CAP

    async def test_complete_without_extra_no_max_tokens_in_body(self):
        seen: dict[str, Any] = {}

        async def handler(request):
            seen["body"] = await request.json()
            return web.json_response(_chat_response("ok"))

        server, chat = await _run_gateway(handler)
        try:
            await chat.complete(
                [{"role": "user", "content": "hi"}],
                [],
            )
        finally:
            await chat.close()
            await server.close()

        assert "max_tokens" not in seen["body"]


class TestParseReplyLength:
    def test_finish_reason_length_adds_truncation_note(self):
        data = _chat_response("some text", finish_reason="length")
        reply = parse_reply(data)
        assert "ответ обрезан" in reply.content

    def test_finish_reason_stop_no_truncation_note(self):
        data = _chat_response("some text", finish_reason="stop")
        reply = parse_reply(data)
        assert "ответ обрезан" not in reply.content


class TestAgentLimitsReplyCapTokens:
    def test_reply_cap_off_by_default_and_on_from_executor_config(self):
        assert AgentLimits().reply_cap_tokens == 0
        assert agent_limits(DevlabConfig()).reply_cap_tokens == 16384

    async def test_agent_loop_passes_reply_cap_tokens_as_max_tokens(self, tmp_path):
        for name, text in {"src/app.py": "VALUE = 1\n"}.items():
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

        model = ScriptedChatModel(tool_reply(TOOL_FINISH, summary="done"))
        spec = AgentSpec(
            test_argv=("python", "-c", "import sys; sys.exit(0)"),
            diff_prefixes=("src/",),
            allow_no_changes=True,
        )
        sandbox = LocalSandbox(tmp_path)
        limits = AgentLimits(reply_cap_tokens=123)
        loop = AgentLoop(
            model,
            ToolBox(sandbox, spec),
            FinishGuard(sandbox, spec),
            limits,
        )
        await loop.run("rules", "task")

        assert model.calls[0][1] is not None
        assert model.calls[0][1]["max_tokens"] == 123

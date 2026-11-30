from __future__ import annotations

import sys

import pytest

from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import AgentLoop, AgentStatus
from sa_home_bot.devlab.agent.model import ModelReply
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import (
    TOOL_EXECUTE,
    TOOL_FINISH,
    TOOL_LIST_FILES,
    ToolBox,
)
from tests.unit.support.fakes import ScriptedChatModel, tool_reply

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")


def make_loop(tmp_path, model, code_mode=False):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("VALUE = 1\n")
    spec = AgentSpec(
        test_argv=GREEN_TEST, diff_prefixes=("src/",), allow_no_changes=True, code_mode=code_mode
    )
    sandbox = LocalSandbox(tmp_path)
    return AgentLoop(model, ToolBox(sandbox, spec), FinishGuard(sandbox, spec))


def user_messages(model):
    return [m["content"] for m in model.seen[-1] if m["role"] == "user"]


@pytest.mark.parametrize(
    ("code_mode", "text_call", "expected_hint_part"),
    [
        (False, "read_file(path='src/app.py')", "инструменты:"),
        (False, "execute(code='print(1)')", "инструменты:"),
        (True, "read_file(path='src/app.py')", "аргументом code"),
        (True, "execute(code='print(1)')", "аргументом code"),
        (True, "print(read('src/app.py'))", "аргументом code"),
    ],
)
async def test_text_call_gets_format_hint(tmp_path, code_mode, text_call, expected_hint_part):
    model = ScriptedChatModel(
        ModelReply(text_call),
        tool_reply(
            TOOL_LIST_FILES if not code_mode else TOOL_EXECUTE,
            "c2",
            prefix="src/" if not code_mode else None,
            code="print(1)" if code_mode else None,
        ),
        tool_reply(TOOL_FINISH, "c3", summary="done"),
    )
    result = await make_loop(tmp_path, model, code_mode).run("rules", "task")
    assert result.status is AgentStatus.FINISHED
    user_msgs = user_messages(model)
    assert len(user_msgs) >= 2
    hint = user_msgs[1]
    assert expected_hint_part in hint


async def test_plain_text_gets_regular_nudge(tmp_path):
    model = ScriptedChatModel(
        ModelReply("готово!"),
        tool_reply(TOOL_LIST_FILES, "c2", prefix="src/"),
        tool_reply(TOOL_FINISH, "c3", summary="done"),
    )
    result = await make_loop(tmp_path, model, code_mode=False).run("rules", "task")
    assert result.status is AgentStatus.FINISHED
    user_msgs = user_messages(model)
    assert len(user_msgs) >= 2
    hint = user_msgs[1]
    assert "Ответ без вызова инструмента не принимается" in hint
    assert "инструменты:" not in hint


async def test_plain_text_gets_code_mode_nudge(tmp_path):
    model = ScriptedChatModel(
        ModelReply("готово!"),
        tool_reply(TOOL_EXECUTE, "c2", code="print(1)"),
        tool_reply(TOOL_FINISH, "c3", summary="done"),
    )
    result = await make_loop(tmp_path, model, code_mode=True).run("rules", "task")
    assert result.status is AgentStatus.FINISHED
    user_msgs = user_messages(model)
    assert len(user_msgs) >= 2
    hint = user_msgs[1]
    assert "Ответ без вызова инструмента не принимается" in hint
    assert "Пиши код в execute" in hint
    assert "аргументом code" not in hint

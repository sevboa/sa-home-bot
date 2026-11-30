from __future__ import annotations

import sys

from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import (
    REPEAT_SKIPPED,
    UNKNOWN_TOOL_CRANE,
    AgentLimits,
    AgentLoop,
    AgentStatus,
    Crane,
)
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE, TOOL_FINISH, ToolBox
from tests.unit.support.fakes import ScriptedChatModel, tool_reply

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")
DEFAULT_FILES = {"src/app.py": "VALUE = 1\n"}


def make_loop(
    tmp_path,
    model,
    spec=None,
    limits=None,
    files=None,
):
    for name, text in (files or DEFAULT_FILES).items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    spec = spec or AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), allow_no_changes=True)
    sandbox = LocalSandbox(tmp_path)
    loop = AgentLoop(
        model,
        ToolBox(sandbox, spec),
        FinishGuard(sandbox, spec),
        limits,
    )
    return loop, sandbox


def make_code_mode_loop(
    tmp_path,
    model,
    spec=None,
    limits=None,
    files=None,
):
    for name, text in (files or DEFAULT_FILES).items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    spec = spec or AgentSpec(
        test_argv=GREEN_TEST, diff_prefixes=("src/",), allow_no_changes=True, code_mode=True
    )
    sandbox = LocalSandbox(tmp_path)
    loop = AgentLoop(
        model,
        ToolBox(sandbox, spec),
        FinishGuard(sandbox, spec),
        limits,
    )
    return loop, sandbox


async def test_unknown_tool_hint_and_no_repeat(tmp_path):
    model = ScriptedChatModel(
        tool_reply("unknown_tool", "c1", arg="value"),
        tool_reply(TOOL_FINISH, "c2", summary="done"),
    )
    loop, _ = make_loop(tmp_path, model)
    result = await loop.run("rules", "task")
    assert result.status is AgentStatus.FINISHED

    unknown_result = model.seen[1][-1]["content"]
    assert "ошибка: неизвестный инструмент 'unknown_tool'" in unknown_result
    assert "Доступные инструменты:" in unknown_result
    assert "list_files" in unknown_result
    assert "Пример правильного вызова:" in unknown_result
    assert "execute(code=" in unknown_result
    assert "Этот вызов не считается повтором" in unknown_result


async def test_three_unknown_tools_triggers_crane(tmp_path):
    model = ScriptedChatModel(
        tool_reply("bad_tool_1", "c1"),
        tool_reply("bad_tool_2", "c2"),
        tool_reply("bad_tool_3", "c3"),
        tool_reply(TOOL_FINISH, "c4", summary="done"),
    )
    limits = AgentLimits(max_steps=10)
    loop, _ = make_loop(tmp_path, model, limits=limits)
    result = await loop.run("rules", "task")

    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.REPEAT
    assert UNKNOWN_TOOL_CRANE in result.reason

    tool_messages = [m for m in result.dialog.messages if m["role"] == "tool"]
    third_tool_result = tool_messages[-1]["content"]
    assert third_tool_result == REPEAT_SKIPPED


async def test_valid_tool_resets_unknown_counter(tmp_path):
    model = ScriptedChatModel(
        tool_reply("bad_tool_1", "c1"),
        tool_reply("list_files", "c2", prefix="src/"),
        tool_reply("bad_tool_2", "c3"),
        tool_reply("bad_tool_3", "c4"),
        tool_reply(TOOL_FINISH, "c5", summary="done"),
    )
    limits = AgentLimits(max_steps=10)
    loop, _ = make_loop(tmp_path, model, limits=limits)
    result = await loop.run("rules", "task")

    assert result.status is AgentStatus.FINISHED

    first_result = model.seen[1][-1]["content"]
    assert "ошибка: неизвестный инструмент 'bad_tool_1'" in first_result
    assert "Этот вызов не считается повтором" in first_result

    third_result = model.seen[3][-1]["content"]
    assert "ошибка: неизвестный инструмент 'bad_tool_2'" in third_result
    assert "Этот вызов не считается повтором" in third_result

    fifth_result = model.seen[4][-1]["content"]
    assert "ошибка: неизвестный инструмент 'bad_tool_3'" in fifth_result
    assert "Этот вызов не считается повтором" in fifth_result


async def test_unknown_tool_not_in_recent_calls(tmp_path):
    model = ScriptedChatModel(
        tool_reply("bad_tool", "c1"),
        tool_reply("bad_tool", "c2"),
        tool_reply("list_files", "c3", prefix="src/"),
        tool_reply(TOOL_FINISH, "c4", summary="done"),
    )
    loop, _ = make_loop(tmp_path, model)
    result = await loop.run("rules", "task")

    assert result.status is AgentStatus.FINISHED

    first_result = model.seen[1][-1]["content"]
    second_result = model.seen[2][-1]["content"]
    assert "ошибка: неизвестный инструмент 'bad_tool'" in first_result
    assert "ошибка: неизвестный инструмент 'bad_tool'" in second_result
    assert "Этот вызов не считается повтором" in first_result
    assert "Этот вызов не считается повтором" in second_result
    assert "Этот вызов ты уже делал" not in first_result
    assert "Этот вызов ты уже делал" not in second_result


async def test_unknown_tool_in_code_mode(tmp_path):
    model = ScriptedChatModel(
        tool_reply("unknown_in_code_mode", "c1"),
        tool_reply(TOOL_EXECUTE, "c2", code='print("hello")'),
        tool_reply(TOOL_FINISH, "c3", summary="done"),
    )
    loop, _ = make_code_mode_loop(tmp_path, model)
    result = await loop.run("rules", "task")

    assert result.status is AgentStatus.FINISHED
    unknown_result = model.seen[1][-1]["content"]
    assert "ошибка: неизвестный инструмент 'unknown_in_code_mode'" in unknown_result
    assert "search" in unknown_result
    assert TOOL_EXECUTE in unknown_result
    assert "Пример правильного вызова:" in unknown_result


async def test_unknown_tool_crane_question_format(tmp_path):
    model = ScriptedChatModel(
        tool_reply("bad1", "c1"),
        tool_reply("bad2", "c2"),
        tool_reply("bad3", "c3"),
        tool_reply(TOOL_FINISH, "c4", summary="done"),
    )
    limits = AgentLimits(max_steps=10)
    loop, _ = make_loop(tmp_path, model, limits=limits)
    result = await loop.run("rules", "task")

    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.REPEAT
    assert result.dialog is not None
    assert "Стоп-кран:" in result.dialog.question
    assert UNKNOWN_TOOL_CRANE in result.dialog.question
    assert "Продолжить" in result.dialog.question
    assert "остановить" in result.dialog.question

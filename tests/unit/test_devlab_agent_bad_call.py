from __future__ import annotations

import sys

import pytest

from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import (
    REPEAT_SKIPPED,
    UNKNOWN_TOOL_REASON,
    AgentLimits,
    AgentLoop,
    AgentStatus,
    Crane,
)
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import (
    SCRIPT_TOOL_NOTE,
    TOOL_EXECUTE,
    TOOL_FINISH,
    TOOL_LIST_FILES,
    ToolBox,
)
from tests.unit.support.draft_script import python_patch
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


def tool_results(model):
    return [m["content"] for m in model.seen[-1] if m["role"] == "tool"]


@pytest.mark.parametrize(
    ("code_mode", "known", "expected"),
    [
        (False, (TOOL_LIST_FILES, {"prefix": "src/"}), ["есть:", TOOL_LIST_FILES]),
        (True, (TOOL_EXECUTE, {"code": "print(1)"}), [TOOL_EXECUTE, "в аргументе code"]),
    ],
)
async def test_unknown_tool_gets_hint_and_is_not_a_repeat(tmp_path, code_mode, known, expected):
    model = ScriptedChatModel(
        tool_reply("execute(code", "c1"),
        tool_reply("execute(code", "c2"),
        tool_reply(known[0], "c3", **known[1]),
        tool_reply(TOOL_FINISH, "c4", summary="done"),
    )
    result = await make_loop(tmp_path, model, code_mode).run("rules", "task")
    assert result.status is AgentStatus.FINISHED
    first, second = tool_results(model)[:2]
    assert first == second
    assert first.startswith("ошибка: инструмента 'execute(code' нет")
    assert all(part in first for part in expected)
    assert "уже делал" not in second


async def test_three_unknown_in_a_row_stop_with_own_reason(tmp_path):
    model = ScriptedChatModel(
        tool_reply("ls()", "c1"),
        tool_reply("glob", "c2"),
        tool_reply("ls()", "c3"),
        tool_reply(TOOL_FINISH, "c4", summary="done"),
    )
    result = await make_loop(tmp_path, model).run("rules", "task")
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.REPEAT
    assert UNKNOWN_TOOL_REASON in result.reason
    assert UNKNOWN_TOOL_REASON in result.dialog.question
    assert [m["content"] for m in result.dialog.messages if m["role"] == "tool"][-1] == (
        REPEAT_SKIPPED
    )


async def test_known_call_resets_unknown_count(tmp_path):
    model = ScriptedChatModel(
        tool_reply("ls()", "c1"),
        tool_reply("ls()", "c2"),
        tool_reply(TOOL_LIST_FILES, "c3", prefix="src/"),
        tool_reply("ls()", "c4"),
        tool_reply("ls()", "c5"),
        tool_reply(TOOL_FINISH, "c6", summary="done"),
    )
    result = await make_loop(tmp_path, model).run("rules", "task")
    assert result.status is AgentStatus.FINISHED


async def test_script_function_called_directly_still_runs_in_code_mode(tmp_path):
    model = ScriptedChatModel(
        tool_reply("read", "c1", path="src/app.py"),
        tool_reply(TOOL_FINISH, "c2", summary="done"),
    )
    result = await make_loop(tmp_path, model, code_mode=True).run("rules", "task")
    assert result.status is AgentStatus.FINISHED
    first = tool_results(model)[0]
    assert first.startswith(SCRIPT_TOOL_NOTE.format(name="read"))


def grep_calls(count):
    return [
        tool_reply(f'grep("VALUE", "src/app.py", context={n})', f"c{n}") for n in range(count)
    ]


async def test_expression_series_with_changing_number_trips_near_repeat(tmp_path):
    limit = AgentLimits().max_near_repeats
    model = ScriptedChatModel(*grep_calls(limit + 2), tool_reply(TOOL_FINISH, "cf", summary="d"))
    result = await make_loop(tmp_path, model, code_mode=True).run("rules", "task")
    assert result.crane is Crane.REPEAT


async def test_paging_through_file_with_new_output_is_not_near_repeat(tmp_path, monkeypatch):
    python_patch(monkeypatch)
    limit = AgentLimits().max_near_repeats
    pages = [
        tool_reply(TOOL_EXECUTE, f"p{n}", code=f'print(read("src/long.py", {n}, {n + 1}))')
        for n in range(1, limit + 3)
    ]
    model = ScriptedChatModel(*pages, tool_reply(TOOL_FINISH, "cf", summary="d"))
    loop = make_loop(tmp_path, model, code_mode=True)
    lines = "".join(f"line_{chr(97 + n)} = '{chr(97 + n) * 3}'\n" for n in range(limit + 3))
    (tmp_path / "src" / "long.py").write_text(lines)
    result = await loop.run("rules", "task")
    assert result.status is AgentStatus.FINISHED


async def test_expression_series_broken_by_edit_is_not_near_repeat(tmp_path):
    limit = AgentLimits().max_near_repeats
    calls = grep_calls(limit - 1)
    calls.append(tool_reply(TOOL_EXECUTE, "e1", code="write('src/app.py', 'VALUE = 2\\n')"))
    calls.extend(
        tool_reply(f'grep("VALUE", "src/app.py", context={n})', f"d{n}") for n in range(limit - 1)
    )
    model = ScriptedChatModel(*calls, tool_reply(TOOL_FINISH, "cf", summary="d"))
    result = await make_loop(tmp_path, model, code_mode=True).run("rules", "task")
    assert result.status is AgentStatus.FINISHED

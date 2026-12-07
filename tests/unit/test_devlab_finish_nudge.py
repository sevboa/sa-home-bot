from __future__ import annotations

import sys

from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import (
    FINISH_REJECTED,
    FINISH_REJECTED_HEAD,
    AgentLimits,
    AgentLoop,
    AgentStatus,
    Crane,
)
from sa_home_bot.devlab.agent.markup import task_paths
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import (
    TOOL_EDIT_FILE,
    TOOL_FINISH,
    TOOL_READ_FILE,
    TOOL_RUN_TESTS,
    ToolBox,
)
from tests.unit.support.fakes import ScriptedChatModel, tool_reply

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")
RED_TEST = (sys.executable, "-c", "print('boom'); import sys; sys.exit(1)")
DEFAULT_FILES = {"src/app.py": "VALUE = 1\n"}


def make_loop(
    tmp_path,
    model,
    spec=None,
    limits=None,
    files=None,
    on_change=None,
    clock=None,
):
    for name, text in (files or DEFAULT_FILES).items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    spec = spec or AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",))
    sandbox = LocalSandbox(tmp_path)
    loop = AgentLoop(
        model,
        ToolBox(sandbox, spec),
        FinishGuard(sandbox, spec),
        limits,
        on_change=on_change,
        **({"clock": clock} if clock else {}),
    )
    return loop, sandbox


def edit(call_id="c1", old="VALUE = 1", new="VALUE = 2"):
    return tool_reply(TOOL_EDIT_FILE, call_id, path="src/app.py", old=old, new=new)


def test_task_paths_finds_paths_after_mark_in_middle_of_line():
    task = "текст `a.py`. **Менять можно только** `b.py`"
    result = task_paths(task)
    assert result == ("b.py",)


def test_task_paths_still_works_when_mark_at_line_start():
    task = "**Менять можно только** `c.py`"
    result = task_paths(task)
    assert result == ("c.py",)


def test_task_paths_ignores_lines_without_mark():
    task = "обычная строка `d.py`"
    result = task_paths(task)
    assert result == ()


def test_finish_nudge_constant_exists_in_loop():
    from sa_home_bot.devlab.agent.loop import FINISH_NUDGE
    assert isinstance(FINISH_NUDGE, str)
    assert len(FINISH_NUDGE) > 0


def test_agent_limits_has_finish_nudge_after():
    limits = AgentLimits()
    assert hasattr(limits, "finish_nudge_after")
    assert isinstance(limits.finish_nudge_after, int)


async def test_green_run_n_steps_without_edits_gets_nudge(tmp_path):
    from sa_home_bot.devlab.agent.loop import FINISH_NUDGE
    nudge_after = 3
    model = ScriptedChatModel(
        edit(),
        tool_reply(TOOL_RUN_TESTS, "t1", paths="tests/unit/test_a.py"),
        tool_reply(TOOL_READ_FILE, "r1", path="src/app.py"),
        tool_reply(TOOL_READ_FILE, "r2", path="src/app.py"),
        tool_reply(TOOL_READ_FILE, "r3", path="src/app.py"),
        tool_reply(TOOL_FINISH, "f1", summary="готово"),
    )
    limits = AgentLimits(max_steps=10, finish_nudge_after=nudge_after)
    loop, _ = make_loop(tmp_path, model, limits=limits)
    await loop.run("правила", "задача")
    all_messages = []
    for seen in model.seen:
        all_messages.extend(seen)
    nudge_found = any(FINISH_NUDGE in str(m.get("content", "")) for m in all_messages)
    assert nudge_found


async def test_red_run_does_not_give_nudge(tmp_path):
    from sa_home_bot.devlab.agent.loop import FINISH_NUDGE
    nudge_after = 2
    spec = AgentSpec(test_argv=RED_TEST, diff_prefixes=("src/",))
    model = ScriptedChatModel(
        edit(),
        tool_reply(TOOL_RUN_TESTS, "t1", paths="tests/unit/test_a.py"),
        tool_reply(TOOL_READ_FILE, "r1", path="src/app.py"),
        tool_reply(TOOL_READ_FILE, "r2", path="src/app.py"),
        tool_reply(TOOL_READ_FILE, "r3", path="src/app.py"),
        tool_reply(TOOL_FINISH, "f1", summary="готово"),
        tool_reply(TOOL_FINISH, "f2", summary="готово"),
        tool_reply(TOOL_FINISH, "f3", summary="готово"),
        tool_reply(TOOL_FINISH, "f4", summary="готово"),
    )
    limits = AgentLimits(max_steps=10, finish_nudge_after=nudge_after)
    loop, _ = make_loop(tmp_path, model, spec=spec, limits=limits)
    await loop.run("правила", "задача")
    all_messages = []
    for seen in model.seen:
        all_messages.extend(seen)
    nudge_found = any(FINISH_NUDGE in str(m.get("content", "")) for m in all_messages)
    assert not nudge_found


async def test_guard_rejection_starts_with_finish_rejected_then_first_reason(tmp_path):
    spec = AgentSpec(test_argv=RED_TEST, diff_prefixes=("src/",))
    model = ScriptedChatModel(
        edit(),
        tool_reply(TOOL_FINISH, "f1", summary="готово"),
        tool_reply(TOOL_FINISH, "f2", summary="готово"),
        tool_reply(TOOL_FINISH, "f3", summary="готово"),
        tool_reply(TOOL_FINISH, "f4", summary="готово"),
    )
    loop, _ = make_loop(tmp_path, model, spec=spec, limits=AgentLimits(max_steps=5))
    result = await loop.run("правила", "задача")
    assert result.status is not AgentStatus.FINISHED
    rejected_text = None
    for seen in model.seen:
        for msg in seen:
            content = msg.get("content", "")
            if msg.get("role") == "tool" and content.startswith(FINISH_REJECTED_HEAD):
                rejected_text = content
                break
        if rejected_text:
            break
    assert rejected_text is not None
    lines = rejected_text.splitlines()
    assert lines[0].startswith(FINISH_REJECTED)
    assert len(lines) > 1
    assert lines[1] != ""


async def test_third_repeat_read_does_not_crane(tmp_path):
    model = ScriptedChatModel(
        tool_reply(TOOL_READ_FILE, "r1", path="src/app.py"),
        tool_reply(TOOL_READ_FILE, "r2", path="src/app.py"),
        tool_reply(TOOL_READ_FILE, "r3", path="src/app.py"),
        tool_reply(TOOL_FINISH, "f1", summary="готово"),
        tool_reply(TOOL_FINISH, "f2", summary="готово"),
        tool_reply(TOOL_FINISH, "f3", summary="готово"),
        tool_reply(TOOL_FINISH, "f4", summary="готово"),
    )
    loop, _ = make_loop(tmp_path, model, limits=AgentLimits(max_steps=10))
    result = await loop.run("правила", "задача")
    assert result.crane is not Crane.REPEAT
    all_messages = []
    for seen in model.seen:
        all_messages.extend(seen)
    found = any("содержимое выше" in str(m.get("content", "")) for m in all_messages)
    assert found


async def test_finish_without_src_edits_not_finished(tmp_path):
    model = ScriptedChatModel(
        tool_reply(TOOL_READ_FILE, "r1", path="src/app.py"),
        tool_reply(TOOL_FINISH, "f1", summary="готово"),
        tool_reply(TOOL_FINISH, "f2", summary="готово"),
        tool_reply(TOOL_FINISH, "f3", summary="готово"),
        tool_reply(TOOL_FINISH, "f4", summary="готово"),
    )
    loop, _ = make_loop(tmp_path, model, limits=AgentLimits(max_steps=5))
    result = await loop.run("правила", "задача")
    assert result.status is not AgentStatus.FINISHED

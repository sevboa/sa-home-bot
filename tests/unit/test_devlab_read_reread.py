from __future__ import annotations

import sys

from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import AgentLimits, AgentLoop
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_FINISH, TOOL_READ_FILE, ToolBox
from tests.unit.support.fakes import ScriptedChatModel, tool_reply

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")
DEFAULT_FILES = {"src/app.py": "VALUE = 1\n"}


def make_loop(tmp_path, model, limits=None):
    for name, text in DEFAULT_FILES.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    spec = AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",))
    sandbox = LocalSandbox(tmp_path)
    loop = AgentLoop(model, ToolBox(sandbox, spec), FinishGuard(sandbox, spec), limits)
    return loop, sandbox


async def test_read_reread_returns_content_above(tmp_path):
    model = ScriptedChatModel(
        tool_reply(TOOL_READ_FILE, "r1", path="src/app.py"),
        tool_reply(TOOL_READ_FILE, "r2", path="src/app.py"),
        tool_reply(TOOL_FINISH, "f1", summary="готово"),
        tool_reply(TOOL_FINISH, "f2", summary="готово"),
        tool_reply(TOOL_FINISH, "f3", summary="готово"),
        tool_reply(TOOL_FINISH, "f4", summary="готово"),
    )
    loop, _ = make_loop(tmp_path, model, limits=AgentLimits(max_steps=10))
    result = await loop.run("правила", "задача")
    all_messages = []
    for seen in model.seen:
        all_messages.extend(seen)
    found = any("содержимое выше" in str(m.get("content", "")) for m in all_messages)
    assert found


async def test_read_reread_does_not_crane(tmp_path):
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
    assert result.crane is None or result.crane.value != "repeat"

from __future__ import annotations

import sys

import pytest

from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import (
    CODE_NUDGE_TEXT,
    NUDGE_TEXT,
    TEXT_CALL_TEXT,
    AgentLoop,
)
from sa_home_bot.devlab.agent.model import ModelReply
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import UNKNOWN_TOOL_EXAMPLE, ToolBox
from tests.unit.support.fakes import ScriptedChatModel

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")
TAGGED = '<tool_call>execute(code="print(ls())")'


async def first_nudge(tmp_path, content, code_mode):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("VALUE = 1\n")
    spec = AgentSpec(
        test_argv=GREEN_TEST, diff_prefixes=("src/",), allow_no_changes=True, code_mode=code_mode
    )
    sandbox = LocalSandbox(tmp_path)
    model = ScriptedChatModel(ModelReply(content), RuntimeError("стоп"))
    loop = AgentLoop(model, ToolBox(sandbox, spec), FinishGuard(sandbox, spec))
    with pytest.raises(RuntimeError):
        await loop.run("rules", "task")
    return model.seen[-1][-1]["content"]


@pytest.mark.parametrize(
    ("content", "code_mode", "expected"),
    [
        (TAGGED, True, TEXT_CALL_TEXT + UNKNOWN_TOOL_EXAMPLE),
        ('read("src/app.py")', True, TEXT_CALL_TEXT + UNKNOWN_TOOL_EXAMPLE),
        (TAGGED, False, TEXT_CALL_TEXT),
        ("готово, всё сделано (см. дифф)", True, CODE_NUDGE_TEXT),
        ("готово, всё сделано (см. дифф)", False, NUDGE_TEXT),
    ],
)
async def test_reply_without_tool_calls_gets_hint_by_content(
    tmp_path, content, code_mode, expected
):
    assert await first_nudge(tmp_path, content, code_mode) == expected

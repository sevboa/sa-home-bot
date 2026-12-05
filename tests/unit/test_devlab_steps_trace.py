from __future__ import annotations

import json
import sys

import pytest

from sa_home_bot.devlab.agent import tools as tools_module
from sa_home_bot.devlab.agent.context import REASONING_FIELD, fold_old_results
from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import AgentLimits, AgentLoop
from sa_home_bot.devlab.agent.model import ModelReply, ToolCall
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.script import worker_argv
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE, ToolBox
from tests.unit.support.fakes import ScriptedChatModel

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")
LONG_CODE = "print(" + "'x'\n" + "# " + "y" * 700 + "\n)"


def make_loop(tmp_path, model, trace, limits=None):
    target = tmp_path / "src/app.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("VALUE = 1\n")
    spec = AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), code_mode=True)
    sandbox = LocalSandbox(tmp_path)
    loop = AgentLoop(
        model,
        ToolBox(sandbox, spec),
        FinishGuard(sandbox, spec),
        limits,
        trace=trace,
    )
    return loop


def call_reply(name, reasoning=None, **arguments):
    reasoning_dict = {REASONING_FIELD: reasoning} if reasoning is not None else {}
    return ModelReply(
        "",
        (ToolCall("c1", name, json.dumps(arguments)),),
        tokens_in=100,
        tokens_out=10,
        reasoning=reasoning_dict,
    )


@pytest.mark.parametrize("code", ["print(1)", LONG_CODE])
async def test_trace_execute_step_writes_full_code(tmp_path, monkeypatch, code):
    monkeypatch.setattr(
        tools_module, "worker_argv", lambda config: worker_argv(config, python=sys.executable)
    )
    entries = []
    model = ScriptedChatModel(call_reply(TOOL_EXECUTE, code=code))
    loop = make_loop(tmp_path, model, entries.append, AgentLimits(max_steps=1))
    await loop.run("правила", "задача")
    call = next(entry for entry in entries if "step" in entry)["calls"][0]
    assert call["code"] == code
    assert call["code_chars"] == len(code)


async def test_trace_step_records_model_reasoning(tmp_path):
    entries = []
    model = ScriptedChatModel(
        call_reply(TOOL_EXECUTE, reasoning="план действий", code="print(1)")
    )
    loop = make_loop(tmp_path, model, entries.append, AgentLimits(max_steps=1))
    await loop.run("правила", "задача")
    step = next(entry for entry in entries if "step" in entry)
    assert step["reasoning"] == "план действий"


async def test_fold_still_drops_old_reasoning_from_history():
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"}]
    for index in range(2):
        messages.append(
            {
                "role": "assistant",
                "content": "",
                REASONING_FIELD: "р" * 30000,
                "tool_calls": [
                    {
                        "id": f"c{index}",
                        "type": "function",
                        "function": {"name": "t", "arguments": "{}"},
                    }
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": f"c{index}", "content": "x" * 100})
    fold_old_results(messages, 3000, 4)
    assert REASONING_FIELD not in messages[2]

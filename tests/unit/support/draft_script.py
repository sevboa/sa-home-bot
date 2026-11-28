from __future__ import annotations

import sys

from sa_home_bot.devlab.agent import tools as tools_module
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.script import worker_argv
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE, ToolBox


def python_patch(monkeypatch):
    monkeypatch.setattr(
        tools_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )


def draft_project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("value = 1\n")
    (tmp_path / "plans").mkdir()
    return tmp_path


def toolbox(root, **spec):
    spec.setdefault("write_prefixes", ("plans/",))
    agent = AgentSpec(code_mode=True, **spec)
    return ToolBox(LocalSandbox(root), agent)


async def run(box, code):
    return (await box.call(TOOL_EXECUTE, {"code": code})).text

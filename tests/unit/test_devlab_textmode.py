import sys

import pytest

from sa_home_bot.devlab.agent import tools as tools_module
from sa_home_bot.devlab.agent.loop import CODE_NUDGE_TEXT, AgentLimits, AgentStatus
from sa_home_bot.devlab.agent.model import ModelError, ModelReply
from sa_home_bot.devlab.agent.script import worker_argv
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.textmode import (
    FUNCTIONS_HEAD,
    NO_CODE_TEXT,
    OBSERVATION,
    TextProtocolChat,
    reply_code,
    text_messages,
)
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE
from tests.unit.support.fakes import ScriptedChatModel
from tests.unit.test_devlab_agent import GREEN_TEST, make_loop

PYTEST_ARGV = (sys.executable, "-m", "pytest", "-q")
TOOLS = [{"type": "function", "function": {"name": TOOL_EXECUTE, "description": "def read(): ..."}}]


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )


def text(body: str) -> ModelReply:
    return ModelReply(body, tokens_in=100, tokens_out=10)


def code_reply(code: str) -> ModelReply:
    return text(f"Thought: шаг.\n```python\n{code}\n```")


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("Thought: x\n```python\nprint(1)\n```", "print(1)\n"),
        ("```py\na = 1\n```\nThought: ещё\n```\nprint(a)\n```", "print(a)\n"),
        ("Thought: x\n```python\nprint(2)\n", "print(2)\n"),
        ("Thought: просто текст", None),
        ("```python\n   \n```", None),
    ],
)
def test_reply_code_takes_last_block(content, code):
    assert reply_code(content) == code


def test_text_messages_turn_calls_into_observations():
    messages = [
        {"role": "system", "content": "правила"},
        {"role": "user", "content": "задача"},
        {
            "role": "assistant",
            "content": "Thought: a",
            "tool_calls": [{"id": "t", "type": "function", "function": {"name": TOOL_EXECUTE}}],
        },
        {"role": "tool", "tool_call_id": "t", "content": "вывод"},
        {"role": "user", "content": "напоминание"},
        {"role": "assistant", "content": "без кода"},
        {"role": "user", "content": CODE_NUDGE_TEXT},
    ]

    shaped = text_messages(messages, TOOLS)

    assert shaped[0]["content"] == f"правила\n\n{FUNCTIONS_HEAD}\ndef read(): ..."
    assert shaped[1] == {"role": "user", "content": "задача"}
    assert shaped[2] == {"role": "assistant", "content": "Thought: a"}
    assert shaped[3] == {"role": "user", "content": f"{OBSERVATION}\nвывод\n\nнапоминание"}
    assert shaped[5] == {"role": "user", "content": f"{OBSERVATION}\n{NO_CODE_TEXT}"}
    assert all("tool_calls" not in message for message in shaped)


async def test_text_protocol_runs_code_blocks_and_finishes(tmp_path):
    inner = ScriptedChatModel(
        text("Thought: думаю"),
        code_reply("edit('src/app.py', 'VALUE = 1', 'VALUE = 2')\nprint(read('src/app.py'))"),
        code_reply("finish('готово')"),
    )
    spec = AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), code_mode=True)
    loop, _ = make_loop(
        tmp_path, TextProtocolChat(inner), spec=spec, files={"src/app.py": "VALUE = 1\n"}
    )

    result = await loop.run("правила", "задача")

    assert result.status is AgentStatus.FINISHED
    assert (tmp_path / "src/app.py").read_text() == "VALUE = 2\n"
    assert all(tools == [] and extra["stop"] == [OBSERVATION] for tools, extra in inner.calls)
    last = inner.seen[-1]
    assert all(message["role"] in ("system", "user", "assistant") for message in last)
    assert NO_CODE_TEXT in last[3]["content"]
    assert last[-1]["content"].startswith(f"{OBSERVATION}\nVALUE = 2")


def set_value(step: int, value: int) -> str:
    return (
        "old = read('src/app.py')\n"
        f"if old != 'VALUE = {value}\\n':\n"
        f"    edit('src/app.py', old, 'VALUE = {value}\\n')\n"
        f"print({step}, run_tests(['tests/test_v.py']).ok)"
    )


TESTS_FILE = (
    "from pathlib import Path\n\nVALUE = int(Path('src/app.py').read_text().split('=')[1])\n\n\n"
    + "".join(f"def test_{i}():\n    assert VALUE >= {i}\n" for i in range(1, 5))
)


@pytest.mark.parametrize(
    ("values", "stopped"),
    [([1, 2, 3, 4, 4], False), ([1, 1, 1, 1], True), ([2, 1, 2, 2, 2], True)],
)
async def test_red_crane_counts_only_runs_without_progress(tmp_path, values, stopped):
    replies = [code_reply(set_value(step, value)) for step, value in enumerate(values)]
    inner = ScriptedChatModel(*replies, ModelError("конец"))
    spec = AgentSpec(test_argv=PYTEST_ARGV, diff_prefixes=("src/", "tests/"), code_mode=True)
    files = {
        "src/app.py": "VALUE = 0\n",
        "tests/test_v.py": TESTS_FILE,
    }
    loop, _ = make_loop(
        tmp_path,
        TextProtocolChat(inner),
        spec=spec,
        files=files,
        limits=AgentLimits(max_red_runs=3),
    )

    result = await loop.run("правила", "задача")

    assert (result.status is AgentStatus.ASKED) is stopped
    if stopped:
        assert "без улучшения" in result.reason

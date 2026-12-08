from __future__ import annotations

import pytest

from sa_home_bot.devlab.agent.markup import ReadLog
from sa_home_bot.devlab.agent.readstate import UNCHANGED_NOTE, RepeatLog

DIGEST = "abc123"
PATH = "f"


def test_repeat_log_same_file_start_different_end_is_repeat():
    log = RepeatLog()
    log.check(PATH, DIGEST, 10, 50, 1)
    result = log.check(PATH, DIGEST, 10, 100, 2)
    expected = UNCHANGED_NOTE.format(path=PATH, call=1)
    assert result == expected


def test_read_log_same_file_start_is_repeat():
    log = ReadLog()
    log.record(PATH, DIGEST, 10, 50, 100, 1)
    result = log.record(PATH, DIGEST, 10, 100, 100, 2)
    assert result is not None


def test_unchanged_note_stable_same_range():
    log = RepeatLog()
    log.check(PATH, DIGEST, 10, 50, 1)
    result1 = log.check(PATH, DIGEST, 10, 50, 2)
    result2 = log.check(PATH, DIGEST, 10, 50, 3)
    result3 = log.check(PATH, DIGEST, 10, 50, 4)
    assert result1 == result2 == result3
    assert result1 != ""


@pytest.mark.asyncio
async def test_toolbox_read_end_before_start_returns_error(tmp_path):
    from sa_home_bot.devlab.agent.sandbox import LocalSandbox
    from sa_home_bot.devlab.agent.spec import AgentSpec
    from sa_home_bot.devlab.agent.tools import ToolBox, ToolError

    (tmp_path / "f.txt").write_text("line1\nline2\nline3\n")
    spec = AgentSpec()
    sandbox = LocalSandbox(tmp_path)
    toolbox = ToolBox(sandbox, spec, read_lines=200)

    with pytest.raises(ToolError) as exc_info:
        await toolbox.call("read_file", {"path": "f.txt", "start_line": 10, "end_line": 5})

    error_text = str(exc_info.value)
    assert error_text.startswith("ошибка")

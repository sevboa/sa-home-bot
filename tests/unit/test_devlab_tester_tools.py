import sys

import pytest

from sa_home_bot.devlab.agent import tools as tools_module
from sa_home_bot.devlab.agent.readstate import STYLE_CB_V5
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.script import worker_argv
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import (
    EXECUTE_DEFINITION_CB_V5,
    TOOL_EXECUTE,
    TOOL_SEARCH,
    ToolBox,
)

PYTEST_ARGV = (sys.executable, "-m", "pytest", "-q")
ASK_REFUSED = "тестер вопросов не задаёт: реши сам и назови решение в finish()"
BASE_NOTE_RED = (
    "упал тест, существовавший до твоих правок: проверь свои правки в tests/ "
    "(фикстуры, фейки), src/ не трогай"
)
BASE_NOTE_OLD = "упал тест, существовавший до твоих правок: сначала проверь код, а не тест"


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_module, "worker_argv", lambda config: worker_argv(config, python=sys.executable)
    )


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("value = 1\n")
    (tmp_path / "test_bad.py").write_text("def test_bad():\n    assert False\n")
    return tmp_path


def make_box(root, expect_red):
    spec = AgentSpec(
        code_mode=True,
        prompt_style=STYLE_CB_V5,
        test_argv=PYTEST_ARGV,
        expect_red=expect_red,
    )
    return ToolBox(LocalSandbox(root), spec)


async def run(box, code):
    return await box.call(TOOL_EXECUTE, {"code": code})


@pytest.mark.parametrize(("expect_red", "owner"), [(True, False), (False, True)])
async def test_execute_description_and_search_offer_ask_owner_by_flag(project, expect_red, owner):
    box = make_box(project, expect_red)
    description = box.definitions[1]["function"]["description"]
    assert ("def ask_owner(" in description) is owner
    assert ("ask_owner" in description) is owner
    if owner:
        assert box.definitions[1] is EXECUTE_DEFINITION_CB_V5
    found = await box.call(TOOL_SEARCH, {"query": "ask"})
    assert ("ask_owner" in found.text) is owner


async def test_ask_owner_in_tester_script_refuses_instead_of_owner(project):
    box = make_box(project, expect_red=True)
    try:
        outcome = await box.call(TOOL_EXECUTE, {"code": "kept = 5\nask_owner('как?')"})
        kept = await box.call(TOOL_EXECUTE, {"code": "print(kept)"})
    finally:
        await box._sandbox.session_close()
    assert outcome.control is None
    assert ASK_REFUSED in outcome.text
    assert outcome.green is None
    assert kept.text == "5"


async def test_ask_owner_without_flag_still_reaches_owner(project):
    box = make_box(project, expect_red=False)
    try:
        outcome = await box.call(TOOL_EXECUTE, {"code": "ask_owner('как?')"})
    finally:
        await box._sandbox.session_close()
    assert outcome.control is not None
    assert outcome.control.tool == "ask_owner"
    assert outcome.control.args == {"question": "как?"}


@pytest.mark.parametrize(("expect_red", "note"), [(True, BASE_NOTE_RED), (False, BASE_NOTE_OLD)])
async def test_base_test_failure_note_follows_flag(project, tmp_path_factory, expect_red, note):
    base = tmp_path_factory.mktemp("base")
    (base / "test_bad.py").write_text("def test_bad():\n    assert False\n")
    sandbox = LocalSandbox(project, LocalSandbox(project).snapshot(), base)
    box = ToolBox(
        sandbox,
        AgentSpec(
            code_mode=True,
            prompt_style=STYLE_CB_V5,
            test_argv=PYTEST_ARGV,
            expect_red=expect_red,
        ),
    )
    try:
        outcome = await run(box, "print(run_tests(['test_bad.py']))")
    finally:
        await sandbox.session_close()
    assert note in outcome.text
    assert outcome.text.count(note) == 1
    assert outcome.green is False


async def test_script_config_carries_expect_red(project, monkeypatch):
    seen = []

    def capture(config):
        seen.append(dict(config))
        return worker_argv(config, python=sys.executable)

    monkeypatch.setattr(tools_module, "worker_argv", capture)
    box = make_box(project, expect_red=True)
    try:
        await box.call(TOOL_EXECUTE, {"code": "print(1)"})
    finally:
        await box._sandbox.session_close()
    assert seen[0]["expect_red"] is True

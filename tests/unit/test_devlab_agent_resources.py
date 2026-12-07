from __future__ import annotations

import json
import sys

import pytest

from sa_home_bot.devlab.agent.loop import PLAN_FINISHED_ON_REPEAT, AgentStatus
from sa_home_bot.devlab.agent.resources import AgentResource, resources_text
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE
from sa_home_bot.devlab.executor.spec import parse_spec
from tests.unit.support.draft_script import draft_project, python_patch, run, toolbox
from tests.unit.support.fakes import ScriptedChatModel, tool_reply
from tests.unit.test_devlab_agent import make_loop
from tests.unit.test_devlab_plan_check import good_plan

STDLIB = (AgentResource("std", "json"),)
RED_TESTS = (
    "import pytest\n\n\n"
    "def test_missing():\n    from app import novelty\n\n\n"
    "def test_behaviour():\n    assert 1 == 2\n"
)
BROKEN_TEST = "def test_broken():\n    assert undefined_name\n"


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    return python_patch(monkeypatch)


@pytest.fixture
def project(tmp_path):
    return draft_project(tmp_path)


def test_project_spec_resources_reach_agent_spec():
    spec = parse_spec(b'[agent]\nresources = [{name = "core", package = "sa_home_node"}]\n')
    agent = AgentSpec.from_project(spec)
    assert agent.resources == (AgentResource("core", "sa_home_node"),)
    assert agent.resources[0].prefix == "ref/core/"


def test_resources_text_lists_prefixes():
    text = resources_text((AgentResource("core", "sa_home_node", "ядро"),), "ru")
    assert "- ref/core/ — sa_home_node (ядро)" in text
    assert resources_text((), "ru") == ""


async def test_resource_files_are_listed_read_and_searched(project):
    box = toolbox(project, resources=STDLIB)
    listed = await run(box, "print('ref/std/__init__.py' in ls('ref/std/'))")
    assert listed.startswith("True")
    assert "ref/std/decoder.py" in await run(box, "print(glob('ref/std/*.py'))")
    assert "JSONDecodeError" in await run(box, "print(read('ref/std/decoder.py')[:4000])")
    assert "ref/std/" in await run(box, "print(grep('class JSONDecodeError', 'ref/'))")
    assert "ref/std/" not in await run(box, "print(ls())")


async def test_resource_is_read_only(project):
    box = toolbox(project, resources=STDLIB)
    out = await run(box, "write('ref/std/x.py', 'x = 1')")
    assert "ресурс только для чтения" in out


async def test_missing_path_names_resources(project):
    box = toolbox(project, resources=STDLIB)
    out = await run(box, "print(ls('sa_home_node/'))")
    assert "[путь sa_home_node/ не найден в проекте; исходники зависимостей" in out
    assert "ref/std/" in out


async def test_repeated_empty_grep_hints_name_may_be_new(project):
    box = toolbox(project)
    assert "не найден уже" not in await run(box, "print(grep('NoSuchName'))")
    assert "«NoSuchName» не найден уже 2 раз" in await run(box, "print(grep('NoSuchName'))")


async def test_reads_after_draft_close_at_double_limit_except_own(project):
    box = toolbox(project, draft_after_reads=1)
    await run(box, "write('plans/p.md', 'черновик')")
    await run(box, "read('src/a.py')\nread('src/a.py')")
    refused = await run(box, "read('src/a.py')")
    assert refused.startswith("Чтение не выполнено: 2 чтений подряд, лимит 1.")
    assert "допиши план в plans/" in refused
    assert "черновик" in await run(box, "print(read('plans/p.md'))")
    await run(box, "write('plans/p.md', 'черновик 2')")
    assert "value = 1" in await run(box, "print(read('src/a.py'))")


async def test_unchanged_plan_suggests_finish(project):
    box = toolbox(project)
    first = await run(box, "write('plans/epic.json', '[]')")
    assert "[план plans/epic.json сохранён. Если план готов — finish()" in first
    again = await run(box, "write('plans/epic.json', '[]')")
    assert "не изменился" in again
    assert "Если план готов — вызови finish()" in again


@pytest.mark.parametrize(
    ("tests", "fragment"),
    [
        (RED_TESTS, "1 — нет нового кода (ImportError/AttributeError), 1 — assert"),
        (BROKEN_TEST, "Почини ошибки в самом тесте"),
    ],
)
async def test_tester_red_run_is_classified(project, tests, fragment):
    (project / "test_new.py").write_text(tests)
    box = toolbox(project, expect_red=True, test_argv=(sys.executable, "-m", "pytest", "-q"))
    out = await run(box, "print(run_tests(['test_new.py']).output)")
    assert fragment in out


async def test_valid_plan_finishes_on_repeat_crane(tmp_path):
    plan = json.dumps(good_plan(), ensure_ascii=False)
    spec = AgentSpec(write_prefixes=("plans/",), plan_check=True, code_mode=True)
    write = tool_reply(TOOL_EXECUTE, "w", code=f"write('plans/epic.json', {plan!r})")
    reply = tool_reply(TOOL_EXECUTE, "s1", code="print(read('plans/epic.json'))")
    model = ScriptedChatModel(write, *[reply] * 12)
    loop, _ = make_loop(tmp_path, model, spec=spec)
    result = await loop.run("s", "t")
    assert result.status is AgentStatus.FINISHED
    assert result.summary == PLAN_FINISHED_ON_REPEAT

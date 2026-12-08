import sys

import pytest

from sa_home_bot.devlab.agent import tools as tools_module
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.script import worker_argv
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE, ToolBox


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("value = 1\n")
    (tmp_path / "plans").mkdir()
    return tmp_path


def toolbox(root, **spec):
    agent = AgentSpec(code_mode=True, write_prefixes=("plans/",), **spec)
    return ToolBox(LocalSandbox(root), agent)


async def run(box, code):
    return (await box.call(TOOL_EXECUTE, {"code": code})).text


def test_refusal_mentions_write_and_draft_path():
    from sa_home_bot.devlab.agent.task_paths import draft_path, free_read_paths

    task_text = """## Менять можно только
plans/test.md

## Образец
tests/unit/test_example.py

## Источники
src/module.py
"""

    free_paths = free_read_paths(task_text)
    assert "tests/unit/test_example.py" in free_paths
    assert "src/module.py" in free_paths

    draft = draft_path(task_text, ("plans/",))
    assert draft == "plans/test.md"


async def test_different_calls_after_limit_dont_trigger_stop_cran(project):
    box = toolbox(project, draft_after_reads=2)

    await run(box, "read('src/a.py')")
    await run(box, "read('src/a.py')")

    refusal1 = await run(box, "read('src/a.py')")
    refusal2 = await run(box, "grep('value')")
    refusal3 = await run(box, "ls()")
    refusal4 = await run(box, "read_many(['src/a.py'])")

    assert "write" in refusal1 or "plans/" in refusal1
    assert "стоп-кран" not in refusal1
    assert "стоп-кран" not in refusal2
    assert "стоп-кран" not in refusal3
    assert "стоп-кран" not in refusal4


async def test_same_call_after_limit_triggers_stop_cran(project):
    box = toolbox(project, draft_after_reads=2)

    await run(box, "read('src/a.py')")
    await run(box, "read('src/a.py')")

    await run(box, "read('src/a.py')")
    await run(box, "read('src/a.py')")

    result = await run(box, "read('src/a.py')")
    assert "стоп-кран" in result or "не выполнено" in result


async def test_empty_ls_glob_grep_dont_consume_limit(project):
    box = toolbox(project, draft_after_reads=3)

    await run(box, "ls('nonexistent/')")
    await run(box, "glob('nonexistent*')")
    await run(box, "grep('nonexistentpattern')")

    result = await run(box, "read('src/a.py')")
    assert "Чтение не выполнено" not in result


async def test_free_reads_dont_consume_limit(project):
    from sa_home_bot.devlab.agent.task_paths import free_read_paths

    task_text = """## Менять можно только
plans/test.md

## Образец
src/sample.py
"""

    free_paths = free_read_paths(task_text)
    assert "src/sample.py" in free_paths

    box = toolbox(project, draft_after_reads=1)

    await run(box, "read('src/a.py')")

    result = await run(box, "read('src/a.py')")
    assert "Чтение не выполнено" in result


async def test_hard_limit_after_draft_works_as_before(project):
    box = toolbox(project, draft_after_reads=2)

    await run(box, "write('plans/draft.md', 'черновик')")

    await run(box, "read('src/a.py')")
    await run(box, "read('src/a.py')")

    result = await run(box, "read('src/a.py')")
    assert "лимит" in result.lower() or "чтени" in result.lower()


def test_task_paths_with_backticks_and_commas():
    from sa_home_bot.devlab.agent.task_paths import draft_path, free_read_paths

    task_text = """## Границы
**Менять можно только** `src/sa_home_bot/devlab/agent/task_paths.py`,
`src/sa_home_bot/devlab/agent/script.py`,
`tests/unit/test_devlab_draft_refusal.py`,
`tests/unit/test_devlab_draft_first.py`.

## Образец
`tests/unit/test_devlab_draft_refusal.py`

## Источники
`src/sa_home_bot/devlab/agent/script.py`
"""

    free_paths = free_read_paths(task_text)
    assert "tests/unit/test_devlab_draft_refusal.py" in free_paths
    assert "src/sa_home_bot/devlab/agent/script.py" in free_paths

    draft = draft_path(task_text, ("src/", "tests/"))
    assert draft == "src/sa_home_bot/devlab/agent/script.py"


def test_task_paths_with_plain_text_still_works():
    from sa_home_bot.devlab.agent.task_paths import draft_path, free_read_paths

    task_text = """## Менять можно только
plans/test.md

## Образец
tests/unit/test_example.py

## Источники
src/module.py
"""

    free_paths = free_read_paths(task_text)
    assert "tests/unit/test_example.py" in free_paths
    assert "src/module.py" in free_paths

    draft = draft_path(task_text, ("plans/",))
    assert draft == "plans/test.md"


async def test_draft_needs_tests_refusal_includes_write_hint(project):
    box = toolbox(project, draft_after_reads=1, expect_red=True)

    await run(box, "read('src/a.py')")

    result = await run(box, "read('src/a.py')")
    assert "Чтение не выполнено" in result
    assert "write(" in result or "tests/" in result

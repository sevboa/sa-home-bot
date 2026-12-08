import sys

import pytest

from sa_home_bot.devlab.agent import tools as tools_module
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.script import worker_argv
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE, ToolBox

REFUSAL = "Чтение не выполнено. В plans/ нет черновика"
OVER = "[лимит чтений превышен:"
OPEN_WRITE_HINT = "новый файл — write(path, content), правка — edit(path, old, new)"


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


async def test_reads_work_until_threshold_then_refused(project):
    box = toolbox(project, draft_after_reads=2)
    assert REFUSAL not in await run(box, "read('src/a.py')\nread('src/a.py')")
    for call in ("read('src/a.py')", "grep('value')", "ls()", "read_many(['src/a.py'])"):
        assert REFUSAL in await run(box, call)
    refused = await run(box, "read('src/a.py')")
    assert refused == (
        "Чтение не выполнено. В plans/ нет черновика, а чтений до черновика 2.\n"
        "Лимит сбрасывается при записи файла в plans/. Следующий шаг: запиши файл в plans/."
    )


async def test_read_many_counts_once(project):
    box = toolbox(project, draft_after_reads=2)
    assert REFUSAL not in await run(box, "read_many(['src/a.py', 'src/a.py', 'src/a.py'])")
    assert REFUSAL not in await run(box, "ls()")
    assert REFUSAL in await run(box, "ls()")


async def test_write_under_prefix_lifts_restriction(project):
    box = toolbox(project, draft_after_reads=2)
    await run(box, "read('src/a.py')\nread('src/a.py')")
    assert REFUSAL in await run(box, "read('src/a.py')")
    await run(box, "write('plans/p.md', 'черновик')")
    out = await run(box, "print(read('src/a.py'))\nprint(len(grep('value')))")
    assert REFUSAL not in out
    assert "value = 1" in out


async def test_edit_under_prefix_lifts_restriction(project):
    (project / "plans" / "p.md").write_text("старое\n")
    box = toolbox(project, draft_after_reads=1)
    await run(box, "read('src/a.py')")
    assert REFUSAL in await run(box, "read('src/a.py')")
    await run(box, "edit('plans/p.md', 'старое', 'новое')")
    assert REFUSAL not in await run(box, "read('src/a.py')")


async def test_zero_disables_limit(project):
    box = toolbox(project, draft_after_reads=0)
    code = "for _ in range(30):\n    read('src/a.py')\nprint('готово')"
    out = await run(box, code)
    assert REFUSAL not in out
    assert "готово" in out


async def test_without_write_prefixes_no_limit(project):
    box = ToolBox(LocalSandbox(project), AgentSpec(code_mode=True, draft_after_reads=1))
    out = await run(box, "read('src/a.py')\nread('src/a.py')\nprint('готово')")
    assert "готово" in out


async def test_write_outside_prefix_does_not_lift(project):
    box = toolbox(project, draft_after_reads=1)
    await run(box, "read('src/a.py')")
    attempt = "try:\n    write('src/b.py', 'x = 1')\nexcept EditError as e:\n    print(e)"
    out = await run(box, attempt)
    assert "вне путей роли" in out
    assert REFUSAL in await run(box, "read('src/a.py')")


async def test_reads_refused_again_until_result_changes(project):
    box = toolbox(project, draft_after_reads=2)
    await run(box, "write('plans/p.md', 'черновик')")
    assert REFUSAL not in await run(box, "read('src/a.py')\nread('src/a.py')")
    over = await run(box, "print(read('src/a.py'))")
    assert over == (
        "value = 1\n\n[лимит чтений превышен: 3 чтений подряд без правки plans/, лимит 2; "
        "чтения выполнены, с 4-го закрываются, кроме своих файлов. Следующий шаг: допиши план "
        "в plans/ или вызови finish(), если план готов. Лимит сбрасывается при записи файла в "
        "plans/ или run_tests().]"
    )
    await run(box, "write('plans/p.md', 'черновик')")
    assert OVER in await run(box, "read('src/a.py')")
    await run(box, "write('plans/p.md', 'черновик и задача')")
    assert OVER not in await run(box, "read('src/a.py')")


@pytest.mark.parametrize(
    "code",
    [
        "write('plans/p.json', '[]')",
        "edit('plans/p.md', 'старое', 'новое')",
    ],
)
async def test_write_and_edit_under_prefix_count_as_draft(project, code):
    (project / "plans" / "p.md").write_text("старое\n")
    box = toolbox(project, draft_after_reads=1)
    await run(box, "read('src/a.py')")
    assert REFUSAL in await run(box, "read('src/a.py')")
    out = await run(box, code + "\nprint(read('src/a.py'))")
    assert REFUSAL not in out
    assert "value = 1" in out
    assert OVER in await run(box, "read('src/a.py')")


@pytest.mark.parametrize(
    "code",
    [
        "with open('plans/p.json', 'w') as f:\n    f.write('[]')",
        "import pathlib\npathlib.Path('plans/p.json').write_text('[]')",
        "import json\nwith open('plans/p.json', 'w') as f:\n    json.dump([], f)",
    ],
)
async def test_open_write_inside_project_is_refused_with_hint(project, code):
    box = toolbox(project, draft_after_reads=1)
    await run(box, "read('src/a.py')")
    assert REFUSAL in await run(box, "read('src/a.py')")
    out = await run(box, code + "\nprint(read('src/a.py'))")
    assert OPEN_WRITE_HINT in out
    assert "value = 1" not in out
    assert not (project / "plans" / "p.json").exists()
    assert REFUSAL in await run(box, "read('src/a.py')")


async def test_rewriting_same_text_by_edit_does_not_reset(project):
    box = toolbox(project, draft_after_reads=1)
    await run(box, "write('plans/p.md', 'черновик')")
    assert REFUSAL not in await run(box, "read('src/a.py')")
    assert OVER in await run(box, "read('src/a.py')")
    assert "чтений подряд" in await run(
        box, "edit('plans/p.md', 'черновик', 'черновик')\nread('src/a.py')"
    )

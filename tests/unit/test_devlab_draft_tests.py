from __future__ import annotations

import pytest

from tests.unit.support.draft_script import (
    draft_project,
    python_patch,
    run,
    toolbox,
)

FIRST = (
    "Сначала запиши черновик результата в plans/, tests/: что знаешь уже сейчас, "
    "пусть неполный. Потом читай код и уточняй файл."
)
DRAFTED = (
    "2 чтений без правки результата: уточни файл в plans/, tests/ тем, что уже "
    "прочитал, потом читай дальше."
)
ONE_TEST = "def test_draft_one():\n    return 1\n"
BASE_TESTS = "def test_base_one():\n    return 1\n\n\ndef test_base_two():\n    return 2\n"


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    return python_patch(monkeypatch)


@pytest.fixture
def project(tmp_path):
    return draft_project(tmp_path)


def box_for_tester(root):
    return toolbox(
        root,
        write_prefixes=("plans/", "tests/"),
        draft_after_reads=2,
        expect_red=True,
    )


@pytest.fixture
def with_base_tests(project):
    (project / "tests").mkdir()
    (project / "tests" / "test_base.py").write_text(BASE_TESTS)
    return project


@pytest.mark.parametrize(
    ("stub",),
    [
        ("write('plans/p.md', 'заглушка')",),
        ("write('tests/test_draft.py', 'STUB = 1')",),
        ("write('plans/p.md', 'def test_draft_one():\\n    return 1\\n')",),
    ],
)
async def test_stub_write_does_not_lift_restriction(project, stub):
    box = box_for_tester(project)
    assert FIRST not in await run(box, "read('src/a.py')\nread('src/a.py')")
    assert FIRST in await run(box, "read('src/a.py')")
    await run(box, stub)
    assert FIRST in await run(box, "read('src/a.py')")


async def test_new_test_file_lifts_restriction(project):
    box = box_for_tester(project)
    await run(box, "read('src/a.py')\nread('src/a.py')")
    assert FIRST in await run(box, "read('src/a.py')")
    await run(box, f"write('tests/test_draft.py', {ONE_TEST!r})")
    out = await run(box, "read('src/a.py')\nread('src/a.py')\nread('src/a.py')")
    assert FIRST not in out
    assert DRAFTED in out


async def test_growth_lifts_but_repeat_does_not(project):
    box = box_for_tester(project)
    await run(box, "read('src/a.py')\nread('src/a.py')")
    assert FIRST in await run(box, "read('src/a.py')")
    await run(box, f"write('tests/test_draft.py', {ONE_TEST!r})")
    out = await run(box, "read('src/a.py')\nread('src/a.py')\nread('src/a.py')")
    assert DRAFTED in out
    grow = (
        "edit('tests/test_draft.py', '    return 1', "
        "'    return 1\\n\\n\\nasync def test_draft_two():\\n    return 2\\n')"
    )
    await run(box, grow)
    assert DRAFTED not in await run(box, "read('src/a.py')\nread('src/a.py')")
    await run(box, "edit('tests/test_draft.py', '    return 2', '    return 3')")
    assert DRAFTED in await run(box, "read('src/a.py')")


async def test_base_tests_do_not_count_but_own_do(with_base_tests):
    box = box_for_tester(with_base_tests)
    await run(box, "read('src/a.py')\nread('src/a.py')")
    assert FIRST in await run(box, "read('src/a.py')")
    await run(box, "write('plans/p.md', 'заглушка')")
    assert FIRST in await run(box, "read('src/a.py')")
    await run(box, f"write('tests/test_draft.py', {ONE_TEST!r})")
    assert FIRST not in await run(box, "read('src/a.py')")


async def test_architect_stub_write_lifts_restriction(project):
    box = toolbox(project, write_prefixes=("plans/", "tests/"), draft_after_reads=2)
    await run(box, "read('src/a.py')\nread('src/a.py')")
    assert FIRST in await run(box, "read('src/a.py')")
    await run(box, "write('plans/p.md', 'заглушка без тестов')")
    assert FIRST not in await run(box, "read('src/a.py')")

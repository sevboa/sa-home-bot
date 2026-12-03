import sys

import pytest

from sa_home_bot.devlab.agent import tools as tools_module
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.script import worker_argv
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE, ToolBox

SOURCE = "".join(f"line {n}\n" for n in range(1, 101))
STYLES = ("cb_v3", "cb_v5")
TEXT_FACT = "[шаблон не регулярное выражение: искал как текст]"


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_module, "worker_argv", lambda config: worker_argv(config, python=sys.executable)
    )


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "a.py").write_text(SOURCE)
    (tmp_path / "src" / "pkg" / "b.py").write_text("def load(x):\n    return 1\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "n.md").write_text("call load(x) here\n")
    return tmp_path


async def run(root, style, code):
    box = ToolBox(
        LocalSandbox(root), AgentSpec(code_mode=True, prompt_style=style, allow_no_changes=True)
    )
    try:
        return await box.call(TOOL_EXECUTE, {"code": code})
    finally:
        await box._sandbox.session_close()


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize(
    "call",
    [
        "read('src/a.py', 2, 3)",
        "read('src/a.py', start=2, end=3)",
        "read('src/a.py', offset=2, limit=2)",
        "read('src/a.py', 2, limit=2)",
    ],
)
async def test_read_accepts_start_end_and_offset_limit(project, style, call):
    outcome = await run(project, style, f"print({call}, end='')")
    assert outcome.text == "line 2\nline 3"


@pytest.mark.parametrize("style", STYLES)
async def test_read_end_below_start_is_a_line_count_and_says_so(project, style):
    outcome = await run(project, style, "print(read('src/a.py', 98, 2), end='')")
    assert outcome.text == (
        "[read: end 2 меньше start 98, взято как число строк: 98-99]\nline 98\nline 99"
    )


@pytest.mark.parametrize("style", STYLES)
async def test_read_numbered_takes_both_forms_and_reports_start_past_end(project, style):
    ok = await run(project, style, "print(read_numbered('src/a.py', offset=2, limit=2))")
    assert ok.text == "2\tline 2\n3\tline 3"
    past = await run(project, style, "read_numbered('src/a.py', 500, 510)")
    assert past.text == "в файле src/a.py 100 строк"


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize(
    "setup",
    ["", "import glob\n", "from glob import glob\n", "import glob as g\nglob = g\n"],
)
async def test_glob_is_one_function_in_every_style(project, style, setup):
    outcome = await run(project, style, f"{setup}print(glob('src/**/*.py'))")
    assert outcome.text == "['src/a.py', 'src/pkg/b.py']"


@pytest.mark.parametrize("style", STYLES)
async def test_glob_module_form_and_import_leave_no_shadow_note(project, style):
    code = "import glob\nprint(glob.glob('src/*.py', recursive=True), list(glob.iglob('docs/*')))"
    outcome = await run(project, style, code)
    assert outcome.text == "['src/a.py'] ['docs/n.md']"


@pytest.mark.parametrize("style", STYLES)
async def test_grep_searches_broken_pattern_as_text_and_says_so(project, style):
    outcome = await run(project, style, "print(grep('load(', 'docs'))")
    assert outcome.text == f"{TEXT_FACT}\n['docs/n.md:1:call load(x) here']"


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize(
    "call",
    [
        "grep('load', ['src', 'docs'])",
        "grep('load', 'src', 'docs')",
        "grep('load', prefix=['src', 'docs'])",
        "grep('load', paths=['src', 'docs'])",
        "grep('load', path='src', file='docs/n.md')",
        "grep(regex='load', path=['src', 'docs'])",
    ],
)
async def test_grep_accepts_several_paths_and_synonyms(project, style, call):
    outcome = await run(project, style, f"print(len({call}))")
    assert outcome.text == "2"


@pytest.mark.parametrize("style", STYLES)
async def test_grep_positional_context_still_works(project, style):
    outcome = await run(project, style, "print(grep('line 5$', 'src/a.py', 1))")
    assert outcome.text == (
        "['src/a.py-4-line 4', 'src/a.py:5:line 5', 'src/a.py-6-line 6']"
    )


@pytest.mark.parametrize("tool", ["finish", "ask_owner"])
@pytest.mark.parametrize("style", STYLES)
async def test_control_calls_cast_non_string_to_str(project, style, tool):
    outcome = await run(project, style, f"{tool}(['итог', 42])")
    assert outcome.control.args == {next(iter(outcome.control.args)): "['итог', 42]"}

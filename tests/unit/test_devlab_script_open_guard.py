import sys

import pytest

from sa_home_bot.devlab.agent.prompt_en import SCRIPT_API_CB_V5_EN
from sa_home_bot.devlab.agent.sandbox import LocalSandbox
from sa_home_bot.devlab.agent.script import parse_reply, request_payload, worker_argv

CONFIG = {
    "closed": [],
    "write_prefixes": [],
    "allowed": [[sys.executable, "-c"]],
    "test_argv": [sys.executable, "-m", "pytest", "-q"],
    "command_timeout": 30,
    "test_timeout": 60,
    "budget": 100,
    "output_chars": 6000,
}

OPEN_WRITE_HINT = "новый файл — write(path, content), правка — edit(path, old, new)"


class Session:
    def __init__(self, root, **config):
        self.sandbox = LocalSandbox(root)
        self.argv = worker_argv({**CONFIG, **config}, python=sys.executable)

    async def run(self, code, timeout_s=120, on_call=None):
        reply = await self.sandbox.session_request(
            self.argv, request_payload(code), timeout_s, on_call
        )
        return reply if reply.data is None else parse_reply(reply.data)

    async def close(self):
        await self.sandbox.session_close()


async def run_script(root, code, on_call=None, **config):
    session = Session(root, **config)
    try:
        return await session.run(code, on_call=on_call)
    finally:
        await session.close()


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("alpha = 1\nbeta = 2\ngamma = 3\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("beta\n")
    return tmp_path


@pytest.mark.parametrize("mode", ["w", "a", "x", "wb", "ab", "xb", "a+b"])
async def test_open_write_mode_inside_project_is_refused_with_hint(project, mode):
    code = f"open('src/c.py', {mode!r})"
    run = await run_script(project, code, write_prefixes=["src/"])
    assert OPEN_WRITE_HINT in run.output
    assert not (project / "src" / "c.py").exists()


@pytest.mark.parametrize(
    ("mode", "literal"),
    [
        ("r", "'alpha = 1\\nbeta = 2\\ngamma = 3\\n'"),
        ("rb", "b'alpha = 1\\nbeta = 2\\ngamma = 3\\n'"),
    ],
)
async def test_open_read_mode_inside_project_stays_plain(project, mode, literal):
    code = f"print(open('src/a.py', {mode!r}).read() == {literal})"
    run = await run_script(project, code, write_prefixes=["src/"])
    assert not run.failed
    assert run.output == "True"


async def test_open_write_outside_role_prefixes_stays_reverted(project):
    before = (project / "src" / "a.py").read_text()
    run = await run_script(project, "open('docs.md', 'w').write('x')", write_prefixes=["src/"])
    assert "вне путей роли" in run.output
    assert not (project / "docs.md").exists()
    assert (project / "src" / "a.py").read_text() == before


def test_cb_v5_write_description_is_for_new_files_and_edits_go_through_edit():
    about = next(text for name, _, text in SCRIPT_API_CB_V5_EN if name == "write")
    assert "create or overwrite" not in about
    assert "new file" in about
    assert "edit(path, old, new)" in about

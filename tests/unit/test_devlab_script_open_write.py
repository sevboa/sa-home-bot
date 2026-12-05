import sys

import pytest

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
KNOWN = "alpha = 1\nbeta = 2\ngamma = 3\n"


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
    (tmp_path / "src" / "a.py").write_text(KNOWN)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("beta\n")
    return tmp_path


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("w", "open('src/c.py', 'w').write('x')"),
        ("a", "open('src/c.py', 'a').write('x')"),
        ("r+", "open('src/c.py', 'r+').write('x')"),
    ],
)
async def test_open_write_mode_inside_project_is_refused_with_hint(project, mode, code):
    run = await run_script(project, code, write_prefixes=["src/"])
    assert OPEN_WRITE_HINT in run.output
    assert not (project / "src" / "c.py").exists()


@pytest.mark.parametrize(
    ("form", "target"),
    [
        ("open({target!r}, 'w').write('x')", "src/c.py"),
        ("with open({target!r}, 'w') as handle:\n    handle.write('x')", "src/c.py"),
        ("print('x', file=open({target!r}, 'w'))", "src/c.py"),
    ],
)
async def test_open_write_form_inside_project_is_refused_with_hint(project, form, target):
    run = await run_script(project, form.format(target=target), write_prefixes=["src/"])
    assert OPEN_WRITE_HINT in run.output
    assert not (project / "src" / "c.py").exists()


@pytest.mark.parametrize(
    ("form", "target"),
    [
        ("open({target!r}, 'w').write('x')", "src/a.py"),
        ("with open({target!r}, 'w') as handle:\n    handle.write('x')", "src/a.py"),
        ("print('x', file=open({target!r}, 'w'))", "src/a.py"),
    ],
)
async def test_open_write_form_keeps_existing_file(project, form, target):
    run = await run_script(project, form.format(target=target), write_prefixes=["src/"])
    assert OPEN_WRITE_HINT in run.output
    assert (project / "src" / "a.py").read_text() == KNOWN


@pytest.mark.parametrize("mode", [None, "r"])
async def test_open_read_mode_inside_project_stays_plain(project, mode):
    suffix = "" if mode is None else f", {mode!r}"
    code = f"print(open('src/a.py'{suffix}).read() == {KNOWN!r})"
    run = await run_script(project, code, write_prefixes=["src/"])
    assert not run.failed
    assert run.output == "True"


async def test_open_write_outside_project_root_stays_plain(project):
    code = "open('../out.txt', 'w').write('side')"
    run = await run_script(project, code, write_prefixes=["src/"])
    assert not run.failed
    assert (project.parent / "out.txt").read_text() == "side"

from __future__ import annotations

import pytest

from sa_home_bot.config import DevlabConfig
from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.sandbox import ExecResult, LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.executor.app import agent_limits
from sa_home_bot.devlab.executor.spec import ProjectSpec

TEST_ARGV = ("python", "-m", "pytest", "-q")
IMPORTER = "tests/unit/test_app.py"


class ScopedSandbox(LocalSandbox):
    def __init__(self, root, digests, grep=ExecResult(0, IMPORTER + "\n")):
        super().__init__(root)
        self._digests = digests
        self._grep = grep
        self.calls: list[list[str]] = []

    async def exec(self, argv, timeout_s):
        self.calls.append(list(argv))
        if argv[0] == "grep":
            return self._grep
        return ExecResult(0, "ok")

    async def changed_paths(self):
        return list(self._digests)

    async def changed_digests(self):
        return dict(self._digests)

    def pytest_calls(self):
        return [argv for argv in self.calls if "pytest" in argv]


async def run_guard(tmp_path, digests, **sandbox_kwargs):
    sandbox = ScopedSandbox(tmp_path, digests, **sandbox_kwargs)
    guard = FinishGuard(sandbox, AgentSpec(test_argv=TEST_ARGV, scoped_tests=True))
    assert await guard.verify_green() == []
    return sandbox


@pytest.mark.parametrize(
    ("digests", "expected"),
    [
        ({"src/pkg/app.py": "x"}, [*TEST_ARGV, IMPORTER]),
        ({"tests/unit/test_b.py": "x"}, [*TEST_ARGV, "tests/unit/test_b.py"]),
        ({"src/pkg/conftest.py": "x"}, list(TEST_ARGV)),
        ({"tests/unit/support/fakes.py": "x"}, list(TEST_ARGV)),
    ],
)
async def test_finish_runs_only_tests_of_changed_code(tmp_path, digests, expected):
    sandbox = await run_guard(tmp_path, digests)
    assert sandbox.pytest_calls() == [expected]


async def test_docs_only_change_runs_no_tests(tmp_path):
    sandbox = await run_guard(tmp_path, {"docs/x.md": "x"})
    assert sandbox.pytest_calls() == []


async def test_grep_failure_falls_back_to_full_run(tmp_path):
    sandbox = await run_guard(tmp_path, {"src/pkg/app.py": "x"}, grep=ExecResult(2, "boom"))
    assert sandbox.pytest_calls() == [list(TEST_ARGV)]


async def test_grep_looks_for_module_and_parent_imports(tmp_path):
    sandbox = await run_guard(tmp_path, {"src/pkg/sub/app.py": "x"})
    grep = next(argv for argv in sandbox.calls if argv[0] == "grep")
    assert "pkg.sub.app" in grep
    assert "from pkg.sub import" in grep


def test_scoped_tests_on_by_default_for_projects():
    assert AgentSpec.from_project(ProjectSpec()).scoped_tests is True
    assert AgentSpec().scoped_tests is False


def test_finish_nudge_after_comes_from_config():
    assert DevlabConfig().agent_finish_nudge_after == 3
    cfg = DevlabConfig(agent_finish_nudge_after=5)
    assert agent_limits(cfg).finish_nudge_after == 5

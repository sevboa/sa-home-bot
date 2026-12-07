from __future__ import annotations

import pytest

from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.sandbox import ExecResult, LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec


class ScopeSandbox(LocalSandbox):
    def __init__(self, root, changed, exec_result=None):
        super().__init__(root)
        if isinstance(changed, dict):
            self._digests = changed
        else:
            self._digests = {p: "x" for p in changed}
        self._exec_result = exec_result or ExecResult(0, "ok")
        self.exec_argv_list = []

    async def exec(self, argv, timeout_s):
        self.exec_argv_list.append(list(argv))
        return self._exec_result

    async def changed_paths(self):
        return list(self._digests)

    async def changed_digests(self):
        return dict(self._digests)


@pytest.mark.asyncio
async def test_ruff_check_scoped_to_changed_py_files(tmp_path):
    sandbox = ScopeSandbox(tmp_path, ["src/a.py", "docs/x.md"])
    spec = AgentSpec(checks=(("ruff", "check", "src", "tests"),))
    guard = FinishGuard(sandbox, spec)
    await guard.verify_green()
    ruff_calls = [argv for argv in sandbox.exec_argv_list if argv[0] == "ruff"]
    assert len(ruff_calls) == 1
    assert ruff_calls[0] == ["ruff", "check", "src/a.py"]


@pytest.mark.asyncio
async def test_ruff_check_skipped_when_no_changed_py_in_scope(tmp_path):
    sandbox = ScopeSandbox(tmp_path, ["docs/x.md"])
    spec = AgentSpec(checks=(("ruff", "check", "src", "tests"),))
    guard = FinishGuard(sandbox, spec)
    await guard.verify_green()
    ruff_calls = [argv for argv in sandbox.exec_argv_list if argv[0] == "ruff"]
    assert len(ruff_calls) == 0


@pytest.mark.asyncio
async def test_ruff_check_excludes_files_outside_check_paths(tmp_path):
    sandbox = ScopeSandbox(tmp_path, ["src/a.py", "scripts/b.py"])
    spec = AgentSpec(checks=(("ruff", "check", "src", "tests"),))
    guard = FinishGuard(sandbox, spec)
    await guard.verify_green()
    ruff_calls = [argv for argv in sandbox.exec_argv_list if argv[0] == "ruff"]
    assert len(ruff_calls) == 1
    assert "scripts/b.py" not in ruff_calls[0]


@pytest.mark.asyncio
async def test_pytest_check_runs_unchanged(tmp_path):
    sandbox = ScopeSandbox(tmp_path, ["src/a.py"])
    spec = AgentSpec(checks=(("python", "-m", "pytest", "-q", "tests/unit/t.py"),))
    guard = FinishGuard(sandbox, spec)
    await guard.verify_green()
    pytest_calls = [argv for argv in sandbox.exec_argv_list if "pytest" in argv]
    assert len(pytest_calls) == 1
    assert pytest_calls[0] == ["python", "-m", "pytest", "-q", "tests/unit/t.py"]


@pytest.mark.asyncio
async def test_ruff_failure_causes_guard_refusal(tmp_path):
    sandbox = ScopeSandbox(tmp_path, ["src/a.py"], exec_result=ExecResult(1, "ruff error"))
    spec = AgentSpec(checks=(("ruff", "check", "src", "tests"),))
    guard = FinishGuard(sandbox, spec)
    failures = await guard.verify_green()
    assert len(failures) == 1
    assert "ruff" in failures[0]


@pytest.mark.asyncio
async def test_ruff_excludes_deleted_files(tmp_path):
    sandbox = ScopeSandbox(tmp_path, {"src/a.py": "x", "src/gone.py": ""})
    spec = AgentSpec(checks=(("ruff", "check", "src", "tests"),))
    guard = FinishGuard(sandbox, spec)
    await guard.verify_green()
    ruff_calls = [argv for argv in sandbox.exec_argv_list if argv[0] == "ruff"]
    assert len(ruff_calls) == 1
    assert ruff_calls[0] == ["ruff", "check", "src/a.py"]


@pytest.mark.asyncio
async def test_ruff_skipped_when_only_deleted_files(tmp_path):
    sandbox = ScopeSandbox(tmp_path, {"src/gone.py": ""})
    spec = AgentSpec(checks=(("ruff", "check", "src", "tests"),))
    guard = FinishGuard(sandbox, spec)
    await guard.verify_green()
    ruff_calls = [argv for argv in sandbox.exec_argv_list if argv[0] == "ruff"]
    assert len(ruff_calls) == 0

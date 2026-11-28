from __future__ import annotations

import sys

import pytest

from sa_home_bot.devlab.agent.guard import RERUN_MAX_IDS, FinishGuard
from sa_home_bot.devlab.agent.sandbox import ExecResult, LocalSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec

PYTEST_ARGV = (sys.executable, "-m", "pytest", "-q")
MINE_ID = "tests/unit/test_blame_mine.py::test_mine"
STRANGER_ID = "tests/unit/test_blame_stranger.py::test_stranger"
FLAKY_ID = "tests/unit/test_blame_flaky.py::test_flaky"
GREEN_PASS = "1 passed in 1s"
SPEC = AgentSpec(test_argv=PYTEST_ARGV)
MANY_IDS = tuple(
    f"tests/unit/test_blame_many_{index}.py::test_many" for index in range(1, 7)
)


def failed_out(ids, passed=0):
    lines = [f"FAILED {test_id} - assert 0" for test_id in ids]
    tail = f"{len(ids)} failed" + (f", {passed} passed" if passed else "") + " in 1s"
    return "\n".join(lines + [tail])


def passed_base(count):
    return ExecResult(0, f"{count} passed in 1s")


def refusal(mine, stranger, flaky, full):
    lines = ["тесты не зелёные:"]
    if mine:
        lines.append("Сломано твоей правкой: " + ", ".join(mine))
    if stranger:
        lines.append("Красные и на базе, не твои — не трогай: " + ", ".join(stranger))
    if flaky:
        lines.append("Нестабильные: " + ", ".join(flaky))
    lines.append(full.failure_summary(SPEC.output_chars, SPEC.test_timeout_s))
    return "\n".join(lines)


class BlameSandbox(LocalSandbox):
    def __init__(self, root, full, base, alone):
        super().__init__(root)
        self._full = full
        self._base = base
        self._alone = alone
        self.exec_calls_ids = []
        self.base_calls_ids = []

    async def exec(self, argv, timeout_s):
        ids = [arg for arg in argv if "::" in arg]
        self.exec_calls_ids.append(ids)
        if len(ids) == 1:
            return self._alone.get(ids[0], ExecResult(0, ""))
        return self._full

    async def exec_on_base(self, argv, timeout_s):
        self.base_calls_ids.append([arg for arg in argv if "::" in arg])
        return self._base


@pytest.mark.parametrize(
    (
        "full_ids",
        "base_result",
        "alone_results",
        "base_failed",
        "mine",
        "stranger",
        "flaky",
    ),
    [
        (
            (MINE_ID, STRANGER_ID),
            ExecResult(1, failed_out((STRANGER_ID,), passed=1)),
            {MINE_ID: ExecResult(1, failed_out((MINE_ID,)))},
            (STRANGER_ID,),
            (MINE_ID,),
            (STRANGER_ID,),
            (),
        ),
        (
            (STRANGER_ID,),
            ExecResult(1, failed_out((STRANGER_ID,))),
            {},
            (STRANGER_ID,),
            (),
            (STRANGER_ID,),
            (),
        ),
        (
            (FLAKY_ID,),
            passed_base(1),
            {FLAKY_ID: ExecResult(0, GREEN_PASS)},
            (),
            (),
            (),
            (FLAKY_ID,),
        ),
        (
            (MINE_ID, FLAKY_ID),
            passed_base(2),
            {MINE_ID: ExecResult(1, failed_out((MINE_ID,))), FLAKY_ID: ExecResult(0, GREEN_PASS)},
            (),
            (MINE_ID,),
            (),
            (FLAKY_ID,),
        ),
        (
            MANY_IDS,
            passed_base(len(MANY_IDS)),
            {},
            (),
            MANY_IDS,
            (),
            (),
        ),
    ],
)
async def test_verify_green_blames_full_run_failures(
    tmp_path, full_ids, base_result, alone_results, base_failed, mine, stranger, flaky
):
    sandbox = BlameSandbox(
        tmp_path, ExecResult(1, failed_out(full_ids)), base_result, alone_results
    )
    guard = FinishGuard(sandbox, AgentSpec(test_argv=PYTEST_ARGV))
    failures = await guard.verify_green()
    full = ExecResult(1, failed_out(full_ids))
    assert failures == ([refusal(mine, stranger, flaky, full)] if mine else [])
    assert guard.excused == ([] if mine else list(stranger))
    assert sandbox.base_calls_ids == [list(full_ids)]
    candidates = [test_id for test_id in full_ids if test_id not in base_failed]
    alone_calls = [] if len(candidates) > RERUN_MAX_IDS else [[tid] for tid in candidates]
    assert sandbox.exec_calls_ids == [[]] + alone_calls

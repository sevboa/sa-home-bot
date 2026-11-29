from __future__ import annotations

import asyncio
import os
import signal

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.agent import sandbox as sandbox_module
from sa_home_bot.devlab.agent.sandbox import PipeSession
from sa_home_bot.devlab.executor import agent_worker as agent_worker_module
from tests.unit import test_devlab_executor as executor_tests
from tests.unit.support.fakes import ScriptedChatModel
from tests.unit.test_devlab_agent_owner import SpySandbox
from tests.unit.test_devlab_agent_worker import FINISH, WRITE_DONE, make_worker, submit
from tests.unit.test_devlab_agent_worker_park import QUESTION_DIALOG, QuestionLoop

env = executor_tests.env

KILL_WAIT_S = 0.05
STOP_TIMEOUT_S = 0.1
OUTER_LIMIT_S = 2.0


class HangingProc:
    def __init__(self) -> None:
        self.pid = os.getpid() + 4_000_000
        self.returncode = None

    def kill(self) -> None:
        return None

    async def wait(self) -> None:
        await asyncio.sleep(3600)


class HungStopSandbox(SpySandbox):
    async def stop(self) -> None:
        self.journal.append("stop")
        await asyncio.sleep(3600)


def refused_killpg(seen: list[tuple[int, int]]):
    def killpg(pid, sig):
        seen.append((pid, sig))
        raise ProcessLookupError(pid)
    return killpg


async def parked_job(env, model, monkeypatch, sandbox_class):
    monkeypatch.setattr(agent_worker_module, "AgentLoop", QuestionLoop)
    journal: list[str] = []
    worker = make_worker(
        env,
        model,
        sandboxes=lambda request: sandbox_class(request.workdir, request.baseline, journal),
    )
    job_id = await submit(env)
    return worker, journal, job_id


async def test_kill_returns_within_limit_when_process_does_not_exit(monkeypatch):
    seen: list[tuple[int, int]] = []
    monkeypatch.setattr(sandbox_module, "SESSION_KILL_WAIT_S", KILL_WAIT_S, raising=False)
    monkeypatch.setattr(os, "killpg", refused_killpg(seen))
    session = PipeSession(("python", "-c", "pass"))
    proc = HangingProc()
    session._proc = proc

    await asyncio.wait_for(session.kill(), timeout=OUTER_LIMIT_S)

    assert seen == [(proc.pid, signal.SIGKILL)]
    assert session._proc is None


async def test_park_with_hanging_stop_sends_question_and_waits_owner(env, monkeypatch):
    monkeypatch.setattr(
        agent_worker_module, "SANDBOX_STOP_TIMEOUT_S", STOP_TIMEOUT_S, raising=False
    )
    model = ScriptedChatModel(WRITE_DONE, FINISH)
    worker, journal, job_id = await parked_job(env, model, monkeypatch, HungStopSandbox)

    assert await asyncio.wait_for(worker.claim_once(), timeout=OUTER_LIMIT_S)

    assert await env.status(job_id) == protocol.STATUS_WAITING_OWNER
    question = await env.store.queue.last_message(job_id, protocol.MSG_QUESTION)
    assert question.payload[protocol.PAYLOAD_TEXT] == QUESTION_DIALOG.question
    assert worker.parked_jobs == [job_id]
    assert worker._busy.holding_for_owner() == [job_id]
    assert journal == ["start", "stop"]


async def test_park_with_normal_stop_waits_owner_as_before(env, monkeypatch):
    monkeypatch.setattr(
        agent_worker_module, "SANDBOX_STOP_TIMEOUT_S", STOP_TIMEOUT_S, raising=False
    )
    model = ScriptedChatModel(WRITE_DONE, FINISH)
    worker, journal, job_id = await parked_job(env, model, monkeypatch, SpySandbox)

    assert await worker.claim_once()

    assert await env.status(job_id) == protocol.STATUS_WAITING_OWNER
    question = await env.store.queue.last_message(job_id, protocol.MSG_QUESTION)
    assert question.payload[protocol.PAYLOAD_TEXT] == QUESTION_DIALOG.question
    assert worker.parked_jobs == [job_id]
    assert worker._busy.holding_for_owner() == [job_id]
    assert journal == ["start", "stop"]

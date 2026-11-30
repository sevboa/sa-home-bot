from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.executor.hub import ExecutorHub, HubRequestError
from tests.unit.support.fakes import ScriptedChatModel
from tests.unit.test_devlab_agent_worker import FINISH, WRITE_DONE, make_worker, submit
from tests.unit.test_devlab_executor import env

__all__ = ["env"]


class WaitingModel(ScriptedChatModel):
    def __init__(self, pause: asyncio.Event | None, *script: Any) -> None:
        super().__init__(*script)
        self.pause = pause

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Any:
        if self.seen and self.pause is not None:
            await asyncio.wait_for(self.pause.wait(), 5)
        return await super().complete(messages, tools)


def spy_uploads(monkeypatch, fail_first: bool) -> tuple[list[list[dict]], asyncio.Event]:
    uploads: list[list[dict]] = []
    first = asyncio.Event()
    original = ExecutorHub.upload_log

    async def spy(self, job_id, name, data):
        entries = [json.loads(line) for line in data.decode().splitlines()]
        uploads.append(entries)
        if any("step" in entry for entry in entries) and not first.is_set():
            first.set()
            if fail_first:
                raise HubRequestError("лог: ClientConnectorError")
        await original(self, job_id, name, data)

    monkeypatch.setattr(ExecutorHub, "upload_log", spy)
    return uploads, first


@pytest.mark.parametrize("fail_first", [False, True])
async def test_steps_uploaded_while_segment_runs(env, monkeypatch, fail_first):
    uploads, first = spy_uploads(monkeypatch, fail_first)
    job_id = await submit(env)
    worker = make_worker(env, WaitingModel(first, WRITE_DONE, FINISH))
    worker._settings = replace(worker._settings, steps_upload_interval_s=0.01)

    assert await worker.claim_once()

    assert await env.status(job_id) == protocol.STATUS_DONE
    during = [entries for entries in uploads if "status" not in entries[-1]]
    assert [e["step"] for e in during[-1] if "step" in e] == [1]
    assert uploads[-1][-1]["status"] == "finished"


async def test_steps_not_uploaded_before_interval(env, monkeypatch):
    uploads, _ = spy_uploads(monkeypatch, fail_first=False)
    job_id = await submit(env)
    worker = make_worker(env, WaitingModel(None, WRITE_DONE, FINISH))

    assert await worker.claim_once()

    assert await env.status(job_id) == protocol.STATUS_DONE
    assert len(uploads) == 1

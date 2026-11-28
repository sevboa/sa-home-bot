from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.executor import mirror as mirror_module
from sa_home_bot.devlab.executor.hub import ExecutorHub, HubRequestError
from sa_home_bot.devlab.executor.mirror import GitError, ProjectMirror, remote_url
from sa_home_bot.devlab.executor.runner import JUNIT_FILE
from sa_home_bot.devlab.executor.spec import external_spec, read_external_rule
from sa_home_bot.devlab.executor.worker import (
    JOBS_DIR,
    STATE_FILE,
    TIMEOUT_EXIT_CODE,
    ExecutorState,
    TestWorker,
    WorkerSettings,
    refused_as_final,
    send_heartbeat,
)
from sa_home_bot.devlab.hub import repos
from sa_home_bot.devlab.hub.app import build_hub_app
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.utils.files import load_model
from tests.unit.support.fakes import FakeNodes, FakeTestRunner
from tests.unit.test_devlab_e2e import Mcp
from tests.unit.test_devlab_git import arun_git, auth, run_git

PROJECT = "demo"
CLIENT = "laptop"
SPEC = b'[test]\ncmd = "python -m pytest -q"\ntimeout_s = 60\n'
EXTERNAL_SPEC = b'[test]\ncmd = "python -m pytest -q -s"\ntimeout_s = 77\n'
PASSED = b"3 passed in 0.10s\n"


class Env:
    def __init__(self, client: TestClient, store: HubStore, tmp_path, tokens) -> None:
        self.client = client
        self.store = store
        self.tmp_path = tmp_path
        self.client_token, self.executor_token = tokens
        self.mcp = Mcp(client, self.client_token)
        self.hubs: list[ExecutorHub] = []
        self.git_url = ""

    @property
    def hub_url(self) -> str:
        return str(self.client.make_url("")).rstrip("/")

    async def start(self) -> None:
        added = await self.mcp.call(protocol.TOOL_PROJECT_ADD, name=PROJECT)
        self.git_url = str(self.client.make_url(added["git_path"]))

    async def push(self, branch: str, files: dict[str, bytes], token: str | None = None) -> str:
        work = self.tmp_path / f"snap-{branch.replace('/', '-')}"
        work.mkdir()
        run_git(work, "init", "-q", "-b", "main")
        for name, data in files.items():
            (work / name).write_bytes(data)
        run_git(work, "add", "-A")
        run_git(work, "commit", "-q", "-m", "snap")
        pushed = await arun_git(
            work,
            *auth(token or self.client_token),
            "push",
            self.git_url,
            f"main:refs/heads/{branch}",
        )
        assert pushed.returncode == 0, pushed.stderr
        return run_git(work, "rev-parse", "HEAD").stdout.strip()

    async def submit(self, ref: str, **kwargs) -> str:
        data = await self.mcp.call(protocol.TOOL_TEST, project=PROJECT, ref=ref, **kwargs)
        return data["job"]["id"]

    def worker(
        self, runner: FakeTestRunner, name: str = "exec", specs_dir: Path | None = None
    ) -> TestWorker:
        hub = ExecutorHub(self.hub_url, self.executor_token)
        self.hubs.append(hub)
        return TestWorker(
            hub,
            runner,
            WorkerSettings(
                hub_url=self.hub_url,
                token=self.executor_token,
                work_dir=self.tmp_path / name,
                poll_interval_s=0.01,
                heartbeat_interval_s=0.01,
                specs_dir=specs_dir,
            ),
        )

    async def status(self, job_id: str) -> str:
        return (await self.store.queue.get_job(job_id)).status

    async def inbox_kinds(self) -> list[str]:
        inbox = await self.mcp.call(protocol.TOOL_INBOX)
        return [m["kind"] for m in inbox[protocol.FIELD_MESSAGES]]


@pytest.fixture
async def env(tmp_path):
    (tmp_path / "hub").mkdir()
    store = HubStore(tmp_path / "hub")
    await store.open()
    tokens = (
        await store.issue_token(CLIENT, protocol.ROLE_CLIENT),
        await store.issue_token("pc", protocol.ROLE_EXECUTOR),
    )
    async with TestClient(TestServer(build_hub_app(store, FakeNodes()))) as client:
        env = Env(client, store, tmp_path, tokens)
        await env.start()
        yield env
        for hub in env.hubs:
            await hub.close()
    await store.close()


async def test_full_test_job_path(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1"
    await env.push(ref, {".devlab.toml": SPEC, "a.txt": b"x"})
    runner = FakeTestRunner(output=PASSED, junit=None)
    worker = env.worker(runner)

    waiting = asyncio.create_task(
        env.mcp.call(protocol.TOOL_TEST, project=PROJECT, ref=ref, wait=30)
    )
    async with asyncio.timeout(20):
        while not await worker.claim_once():
            await asyncio.sleep(0.02)
    data = await waiting

    result = data["result"]
    assert result[protocol.PAYLOAD_EXIT_CODE] == 0
    assert result[protocol.PAYLOAD_SUMMARY] == {
        protocol.SUMMARY_PASSED: 3,
        protocol.SUMMARY_FAILED: 0,
        protocol.SUMMARY_ERRORS: 0,
        protocol.SUMMARY_SKIPPED: 0,
    }
    assert result[protocol.PAYLOAD_TAIL] == PASSED.decode()
    (request,) = runner.requests
    assert request.argv == ("python", "-m", "pytest", "-q", f"--junitxml={JUNIT_FILE}")
    assert request.timeout_s == 60
    assert {"a.txt", ".devlab.toml"} <= set(runner.workdir_files)
    assert not (env.tmp_path / "exec" / JOBS_DIR / data["job"]["id"]).exists()

    log = await env.mcp.call(protocol.TOOL_TEST_LOG, id=data["job"]["id"])
    assert log["text"] == PASSED.decode()
    assert not await repos.branch_exists(env.store.git_root, PROJECT, ref)
    assert await env.status(data["job"]["id"]) == protocol.STATUS_DONE


async def test_external_spec_wins_over_repo_spec(env):
    specs = env.tmp_path / "specs"
    specs.mkdir()
    (specs / f"{PROJECT}.toml").write_bytes(EXTERNAL_SPEC)
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1"
    await env.push(ref, {".devlab.toml": SPEC, "a.txt": b"x"})
    runner = FakeTestRunner(output=PASSED, junit=None)
    worker = env.worker(runner, specs_dir=specs)
    job_id = await env.submit(ref)
    assert await worker.claim_once()

    (request,) = runner.requests
    assert request.argv == ("python", "-m", "pytest", "-q", "-s", f"--junitxml={JUNIT_FILE}")
    assert request.timeout_s == 77
    assert await env.status(job_id) == protocol.STATUS_DONE


async def test_missing_external_spec_falls_back_to_repo(env):
    specs = env.tmp_path / "specs-empty"
    specs.mkdir()
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1"
    await env.push(ref, {".devlab.toml": SPEC})
    runner = FakeTestRunner(output=PASSED)
    worker = env.worker(runner, specs_dir=specs)
    job_id = await env.submit(ref)
    assert await worker.claim_once()

    (request,) = runner.requests
    assert request.timeout_s == 60
    assert await env.status(job_id) == protocol.STATUS_DONE


async def test_junit_and_job_overrides(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/2"
    await env.push(ref, {".devlab.toml": SPEC})
    junit = (
        b'<testsuite><testcase classname="t.a" name="ok"/>'
        b'<testcase classname="t.a" name="bad"><failure message="boom"/></testcase></testsuite>'
    )
    runner = FakeTestRunner(output=b"garbage", exit_code=1, junit=junit)
    job_id = await env.submit(ref, cmd="pytest -q", args=["-k", "x"])
    worker = env.worker(runner)
    assert await worker.claim_once()

    (request,) = runner.requests
    assert request.argv == ("pytest", "-q", "-k", "x", f"--junitxml={JUNIT_FILE}")
    message = await env.store.queue.last_message(job_id, protocol.MSG_TEST_DONE)
    payload = message.payload
    assert payload[protocol.PAYLOAD_EXIT_CODE] == 1
    assert payload[protocol.PAYLOAD_SUMMARY][protocol.SUMMARY_FAILED] == 1
    assert payload[protocol.PAYLOAD_SUMMARY][protocol.SUMMARY_PASSED] == 1
    assert payload[protocol.PAYLOAD_FAILURES] == [
        {protocol.FAILURE_NAME: "t.a::bad", protocol.FAILURE_EXCERPT: "boom"}
    ]
    uploaded = await env.mcp.call(protocol.TOOL_TEST_LOG, id=job_id, file=protocol.LOG_FILE_JUNIT)
    assert "testcase" in uploaded["text"]


async def test_timeout_is_reported_as_exit_124(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/3"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    worker = env.worker(FakeTestRunner(output=b"slow", exit_code=-9, timed_out=True))
    assert await worker.claim_once()
    payload = (await env.store.queue.last_message(job_id, protocol.MSG_TEST_DONE)).payload
    assert payload[protocol.PAYLOAD_EXIT_CODE] == TIMEOUT_EXIT_CODE
    assert payload[protocol.PAYLOAD_TAIL].endswith("slow")


async def test_non_test_ref_is_not_deleted(env):
    await env.push(f"{protocol.BASE_BRANCH_PREFIX}x", {".devlab.toml": SPEC})
    job_id = await env.submit(f"{protocol.BASE_BRANCH_PREFIX}x")
    assert await env.worker(FakeTestRunner(output=PASSED)).claim_once()
    assert await env.status(job_id) == protocol.STATUS_DONE
    assert await repos.branch_exists(env.store.git_root, PROJECT, f"{protocol.BASE_BRANCH_PREFIX}x")


@pytest.mark.parametrize(
    ("spec", "error", "expected"),
    [
        (SPEC, RuntimeError("boom"), "boom"),
        (b"", None, "не задана команда"),
        (b"[test", None, ".devlab.toml"),
    ],
)
async def test_executor_errors_become_failed_and_loop_survives(env, spec, error, expected):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/4"
    await env.push(ref, {".devlab.toml": spec} if spec else {"a.txt": b"x"})
    job_id = await env.submit(ref)
    worker = env.worker(FakeTestRunner(error=error))
    assert await worker.claim_once()

    assert await env.status(job_id) == protocol.STATUS_FAILED
    failed = await env.store.queue.last_message(job_id, protocol.MSG_FAILED)
    assert expected in failed.payload[protocol.PAYLOAD_TEXT]
    assert not await repos.branch_exists(env.store.git_root, PROJECT, ref)

    ref2 = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/5"
    await env.push(ref2, {".devlab.toml": SPEC})
    job2 = await env.submit(ref2)
    assert await env.worker(FakeTestRunner(output=PASSED)).claim_once()
    assert await env.status(job2) == protocol.STATUS_DONE


async def test_unknown_ref_fails_job(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/6"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    run_git(
        repos.repo_path(env.store.git_root, PROJECT),
        "update-ref",
        "-d",
        f"{protocol.HEADS_REF_PREFIX}{ref}",
    )
    assert await env.worker(FakeTestRunner()).claim_once()
    assert await env.status(job_id) == protocol.STATUS_FAILED


async def test_stop_cancels_running_job(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/7"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    runner = FakeTestRunner(block=True)
    worker = env.worker(runner)

    running = asyncio.create_task(worker.claim_once())
    async with asyncio.timeout(20):
        await runner.started.wait()
    await env.mcp.call(protocol.TOOL_STOP, id=job_id)
    await worker.poll_once()
    assert await running

    assert runner.cancelled == [job_id]
    assert await env.status(job_id) == protocol.STATUS_STOPPED
    kinds = await env.inbox_kinds()
    assert protocol.MSG_STOPPED in kinds
    assert protocol.MSG_TEST_DONE not in kinds
    assert not await repos.branch_exists(env.store.git_root, PROJECT, ref)


class CancelAfterRunRunner(FakeTestRunner):
    async def run(self, request):
        result = await super().run(request)
        asyncio.current_task().cancel()
        return result


async def test_cancel_after_run_still_delivers_test_done(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/8"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    worker = env.worker(CancelAfterRunRunner(output=PASSED))

    with pytest.raises(asyncio.CancelledError):
        await worker.claim_once()

    assert await env.status(job_id) == protocol.STATUS_DONE
    assert protocol.MSG_TEST_DONE in await env.inbox_kinds()
    assert worker.jobs == []
    assert load_model(ExecutorState, env.tmp_path / "exec" / STATE_FILE).current is None
    assert not await repos.branch_exists(env.store.git_root, PROJECT, ref)


class CancelDuringRunRunner(FakeTestRunner):
    async def run(self, request):
        self.requests.append(request)
        asyncio.current_task().cancel()
        await asyncio.sleep(0)


async def test_cancel_during_run_keeps_current_for_recover(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/9"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    worker = env.worker(CancelDuringRunRunner())

    with pytest.raises(asyncio.CancelledError):
        await worker.claim_once()

    assert worker.jobs == []
    assert load_model(ExecutorState, env.tmp_path / "exec" / STATE_FILE).current == job_id
    assert protocol.MSG_TEST_DONE not in await env.inbox_kinds()


async def test_cursor_survives_restart(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/8"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    runner = FakeTestRunner(block=True)
    first = env.worker(runner)
    running = asyncio.create_task(first.claim_once())
    async with asyncio.timeout(20):
        await runner.started.wait()
    await env.mcp.call(protocol.TOOL_STOP, id=job_id)
    await first.poll_once()
    await running
    assert first.cursor > 0

    second = env.worker(FakeTestRunner())
    assert second.cursor == first.cursor
    messages, cursor = await second._hub.poll(second.cursor)
    assert messages == []
    assert cursor == first.cursor


async def orphan_job(env, name, ref, attempts=0):
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    worker = env.worker(FakeTestRunner(), name)
    claimed = await worker._hub.claim([protocol.JOB_KIND_TEST])
    assert claimed.id == job_id
    await worker._mirror(PROJECT).fetch()
    state_path = env.tmp_path / name / STATE_FILE
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(ExecutorState(current=job_id, project=PROJECT, ref=ref).model_dump_json())
    return job_id, state_path


async def test_restart_requeues_orphaned_job(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/9"
    job_id, state_path = await orphan_job(env, "exec", ref)

    restarted = env.worker(FakeTestRunner())
    await restarted.recover()
    assert await env.status(job_id) == protocol.STATUS_QUEUED
    assert json.loads(state_path.read_text())["current"] is None
    assert await repos.branch_exists(env.store.git_root, PROJECT, ref)
    assert protocol.MSG_FAILED not in await env.inbox_kinds()


async def test_restart_after_limit_fails_job_and_drops_branch(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/10"
    job_id, state_path = await orphan_job(env, "exec", ref)
    state = ExecutorState(current=job_id, project=PROJECT, ref=ref).model_dump_json()
    for _ in range(protocol.TEST_MAX_REQUEUES):
        await env.worker(FakeTestRunner()).recover()
        assert await env.status(job_id) == protocol.STATUS_QUEUED
        await env.store.queue.claim("pc", [], [protocol.JOB_KIND_TEST])
        state_path.write_text(state)
    await env.worker(FakeTestRunner()).recover()
    assert await env.status(job_id) == protocol.STATUS_FAILED
    assert not await repos.branch_exists(env.store.git_root, PROJECT, ref)


async def test_recover_falls_back_to_failed_for_old_hub(env, monkeypatch):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/11"
    job_id, state_path = await orphan_job(env, "exec", ref)
    restarted = env.worker(FakeTestRunner())
    original = restarted._hub.post

    async def old_hub_post(job, kind, payload):
        if kind == protocol.MSG_REQUEUE:
            raise HubRequestError("недопустим", 400)
        return await original(job, kind, payload)

    monkeypatch.setattr(restarted._hub, "post", old_hub_post)
    await restarted.recover()
    assert await env.status(job_id) == protocol.STATUS_FAILED
    assert json.loads(state_path.read_text())["current"] is None
    assert not await repos.branch_exists(env.store.git_root, PROJECT, ref)


async def test_recover_network_error_keeps_current_and_retries(env, monkeypatch):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/12"
    job_id, state_path = await orphan_job(env, "exec", ref)
    restarted = env.worker(FakeTestRunner())
    original = restarted._hub.post

    async def broken_post(job, kind, payload):
        raise HubRequestError("сеть")

    monkeypatch.setattr(restarted._hub, "post", broken_post)
    await restarted.recover()
    assert await env.status(job_id) == protocol.STATUS_RUNNING
    assert json.loads(state_path.read_text())["current"] == job_id
    assert await repos.branch_exists(env.store.git_root, PROJECT, ref)

    monkeypatch.setattr(restarted._hub, "post", original)
    await restarted.recover()
    assert await env.status(job_id) == protocol.STATUS_QUEUED
    assert json.loads(state_path.read_text())["current"] is None


async def test_both_messages_refused_clears_current_and_keeps_branch(env, monkeypatch):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/14"
    job_id, state_path = await orphan_job(env, "exec", ref)
    restarted = env.worker(FakeTestRunner())

    async def refusing_post(job, kind, payload):
        raise HubRequestError("отказ", 400)

    monkeypatch.setattr(restarted._hub, "post", refusing_post)
    await restarted.recover()
    assert json.loads(state_path.read_text())["current"] is None
    assert await repos.branch_exists(env.store.git_root, PROJECT, ref)


@pytest.mark.parametrize(
    ("status", "branch_kept"),
    [("done", False), ("failed", False), ("stopped", False), ("queued", True)],
)
async def test_refusal_shows_final_status_drops_branch(env, monkeypatch, status, branch_kept):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/15"
    job_id, state_path = await orphan_job(env, "exec", ref)
    restarted = env.worker(FakeTestRunner())

    async def refusing_post(job, kind, payload):
        raise HubRequestError(f"задание {job}: переход {status} → failed недопустим", 400)

    monkeypatch.setattr(restarted._hub, "post", refusing_post)
    await restarted.recover()
    assert json.loads(state_path.read_text())["current"] is None
    assert await repos.branch_exists(env.store.git_root, PROJECT, ref) is branch_kept


async def test_hub_reports_structured_status_and_recover_drops_branch(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/17"
    job_id, state_path = await orphan_job(env, "exec", ref)
    restarted = env.worker(FakeTestRunner())
    await restarted._hub.post(job_id, protocol.MSG_FAILED, {})
    with pytest.raises(HubRequestError) as info:
        await restarted._hub.post(job_id, protocol.MSG_FAILED, {})
    assert info.value.refused_status == protocol.STATUS_FAILED
    await restarted.recover()
    assert json.loads(state_path.read_text())["current"] is None
    assert not await repos.branch_exists(env.store.git_root, PROJECT, ref)


@pytest.mark.parametrize(
    "exc,final",
    [
        (HubRequestError("x", 400, "done"), True),
        (HubRequestError("переход done → failed", 400, "queued"), False),
        (HubRequestError("переход stopped → failed недопустим", 400), True),
        (HubRequestError("задание x: step_done в статусе stopped невозможен", 400), True),
        (HubRequestError("задание x: step_done в статусе running невозможен", 400), False),
        (HubRequestError("отказ", 400), False),
    ],
)
def test_refused_as_final_prefers_field_and_falls_back_to_text(exc, final):
    assert refused_as_final(exc) == final


def test_external_spec_found_or_missing(tmp_path):
    (tmp_path / "demo.toml").write_bytes(SPEC)
    assert external_spec(tmp_path, "demo") == tmp_path / "demo.toml"
    assert external_spec(tmp_path, "other") is None
    assert external_spec(None, "demo") is None


def test_external_rule_reads_inside_and_blocks_escape(tmp_path):
    (tmp_path / "RULES.md").write_bytes(b"abc")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "more.md").write_bytes(b"xyz")
    escape = tmp_path.parent / "escape.md"
    escape.write_bytes(b"secret")
    assert read_external_rule(tmp_path, "RULES.md") == b"abc"
    assert read_external_rule(tmp_path, "sub/more.md") == b"xyz"
    assert read_external_rule(tmp_path, "missing.md") is None
    assert read_external_rule(tmp_path, "../escape.md") is None


async def test_failed_post_failure_keeps_current_and_branch(env, monkeypatch):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/13"
    await env.push(ref, {"a.txt": b"x"})
    job_id = await env.submit(ref)
    worker = env.worker(FakeTestRunner())

    async def broken_post(job, kind, payload):
        raise HubRequestError("сеть")

    monkeypatch.setattr(worker._hub, "post", broken_post)
    assert await worker.claim_once()
    state = load_model(ExecutorState, env.tmp_path / "exec" / STATE_FILE)
    assert (state.current, state.ref) == (job_id, ref)
    assert await repos.branch_exists(env.store.git_root, PROJECT, ref)


async def test_heartbeat_reports_busy(env):
    worker = env.worker(FakeTestRunner())
    await worker.beat()
    assert await env.store.executor_alive()
    row = await env.store._db.conn.execute("SELECT data FROM heartbeats")
    assert json.loads((await row.fetchone())["data"]) == {
        protocol.FIELD_BUSY: False,
        protocol.FIELD_JOBS: [],
    }


async def test_run_loop_picks_up_job(env):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/10"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    worker = env.worker(FakeTestRunner(output=PASSED))
    loop = asyncio.create_task(worker.run())
    try:
        async with asyncio.timeout(30):
            while await env.status(job_id) != protocol.STATUS_DONE:
                await asyncio.sleep(0.05)
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
    assert await env.store.executor_alive()


async def test_token_stays_out_of_git_argv_and_logs(env, monkeypatch, caplog):
    seen: list[tuple[list[str], dict[str, str]]] = []
    real_run = mirror_module.run

    async def spy(argv, **kwargs):
        seen.append((list(argv), dict(kwargs.get("env") or {})))
        return await real_run(argv, **kwargs)

    monkeypatch.setattr(mirror_module, "run", spy)
    caplog.set_level(logging.DEBUG)
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/11"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    assert await env.worker(FakeTestRunner(output=PASSED)).claim_once()

    assert await env.status(job_id) == protocol.STATUS_DONE
    assert len(seen) >= 4
    for argv, environ in seen:
        assert env.executor_token not in " ".join(argv)
        assert env.executor_token in environ["GIT_CONFIG_VALUE_0"]
    assert env.executor_token not in caplog.text


async def test_git_error_does_not_leak_token(env):
    bad = "dlh_" + "z" * 40
    mirror = ProjectMirror(env.tmp_path / "m.git", remote_url(env.hub_url, PROJECT), bad)
    with pytest.raises(GitError) as raised:
        await mirror.fetch()
    assert bad not in str(raised.value)


async def test_heartbeat_takes_hub_queue_into_busy(env):
    worker = env.worker(FakeTestRunner())
    await worker.beat()
    assert not worker._busy.busy()
    await env.store.queue.submit(CLIENT, PROJECT, "model", "task")
    await worker.beat()
    assert worker._busy.busy()


async def test_send_heartbeat_returns_hub_reply(env):
    worker = env.worker(FakeTestRunner())
    reply = await send_heartbeat(worker._hub, worker._busy, [], None)
    assert protocol.FIELD_SILENCE in reply and reply[protocol.FIELD_SILENCE] is None


async def test_undelivered_failed_blocks_next_claim_until_delivered(env, monkeypatch):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/13"
    await env.push(ref, {"a.txt": b"x"})
    first = await env.submit(ref)
    worker = env.worker(FakeTestRunner())
    original = worker._hub.post
    broken = {"on": True}

    async def flaky_post(job, kind, payload):
        if broken["on"] and kind == protocol.MSG_FAILED:
            raise HubRequestError("сеть")
        return await original(job, kind, payload)

    monkeypatch.setattr(worker._hub, "post", flaky_post)
    assert await worker.claim_once()
    state_path = env.tmp_path / "exec" / STATE_FILE
    saved = json.loads(state_path.read_text())
    assert saved["current"] == first and saved["pending_failed"]

    second = await env.submit(ref)
    assert not await worker.claim_once()
    assert await env.status(second) == protocol.STATUS_QUEUED
    assert await env.status(first) == protocol.STATUS_RUNNING

    broken["on"] = False
    assert await worker.claim_once()
    assert await env.status(first) == protocol.STATUS_FAILED
    saved = json.loads(state_path.read_text())
    assert saved["pending_failed"] is None and saved["current"] is None

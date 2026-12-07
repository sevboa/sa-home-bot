from __future__ import annotations

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.utils.process import run

CLIENT = "claude"
EXECUTOR = "mycraft"
MODEL = "qwen"
PROJECT = "demo"
BASE = "base/start"
NOTE = "правь ветку аккуратно"
QUESTION = "какой файл править для теста?"
ANSWER = "правь src/m0.py и верни задание"
LOG_LINE = "tail-маркер 12345"
S = protocol
ANSWER_WITH_LABEL = S.ANSWER_REPLY + " " + ANSWER


def plan(count=2):
    return [
        {
            "title": f"заголовок {i}",
            "goal": f"# тело {i}",
            "bounds": "b",
            "model": MODEL,
            "paths": [f"src/m{i}.py", f"tests/unit/test_m{i}.py"],
            "depends_on": [i - 1] if i else [],
        }
        for i in range(count)
    ]


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    await hub_store.add_project(PROJECT)
    await git(
        hub_store,
        "update-ref",
        S.HEADS_REF_PREFIX + BASE,
        await commit(hub_store, None, "a.txt", "base"),
    )
    yield hub_store
    await hub_store.close()


def repo_of(store):
    return str(store.git_root / f"{PROJECT}{S.GIT_REPO_SUFFIX}")


async def git(store, *argv):
    result = await run(["git", "--git-dir", repo_of(store), *argv])
    assert result.returncode == 0, result.stderr_text
    return result.stdout_text.strip()


async def commit(store, parent, name, content):
    blob = await git_input(store, content)
    base_tree = await git(store, "rev-parse", f"{parent}^{{tree}}") if parent else None
    lines = []
    if base_tree:
        listing = await git(store, "ls-tree", base_tree)
        lines = [line for line in listing.splitlines() if not line.endswith("\t" + name)]
    lines.append(f"100644 blob {blob}\t{name}")
    tree = await mktree(store, "\n".join(lines) + "\n")
    args = ["-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-m", name]
    if parent:
        args += ["-p", parent]
    return await git(store, *args)


async def git_input(store, content):
    result = await run(
        ["git", "--git-dir", repo_of(store), "hash-object", "-w", "--stdin"],
        input=content.encode(),
    )
    return result.stdout_text.strip()


async def mktree(store, entries):
    result = await run(["git", "--git-dir", repo_of(store), "mktree"], input=entries.encode())
    assert result.returncode == 0, result.stderr_text
    return result.stdout_text.strip()


async def executor_finishes(store, job_id, name="f.txt", parent=None, content="x"):
    job = await store.queue.get_job(job_id)
    parent = parent or await git(store, "rev-parse", S.HEADS_REF_PREFIX + job.base_branch)
    sha = await commit(store, parent, name, content)
    await git(store, "update-ref", S.HEADS_REF_PREFIX + S.AGENT_BRANCH_PREFIX + job_id, sha)
    await store.queue.post_from_executor(job_id, S.MSG_DONE, {}, executor=EXECUTOR)
    return sha


async def claim(store):
    job = await store.queue.claim(EXECUTOR, [MODEL])
    assert job is not None
    return job


async def fail(store, job):
    await store.queue.post_from_executor(job.id, S.MSG_FAILED, {}, executor=EXECUTOR)
    return job


async def submit(store, tasks=None, notes=None):
    args = [CLIENT, PROJECT, BASE, plan() if tasks is None else tasks]
    if notes is None:
        return await store.epics.submit(*args)
    return await store.epics.submit(*args, notes=notes)


async def write_log(store, job_id, content):
    path = store.logs_root / job_id / S.LOG_FILE_STEPS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + "\n")


async def ask_question(store, job_id, text):
    await store.queue.post_from_executor(
        job_id, S.MSG_QUESTION, {S.PAYLOAD_TEXT: text}, executor=EXECUTOR
    )


async def architect_jobs(store):
    jobs = await store.queue.list_jobs(CLIENT)
    return [job for job in jobs if job.params.get(S.PARAM_PROFILE) == "architect-answer"]


async def report_done(store, arch, text=ANSWER):
    job = await claim(store)
    assert job.id == arch.id
    await store.queue.post_from_executor(
        arch.id, S.MSG_DONE, {S.PAYLOAD_SUMMARY: text}, executor=EXECUTOR
    )
    return arch


async def answer_architect(store, text=ANSWER):
    architects = await architect_jobs(store)
    assert len(architects) == 1
    return await report_done(store, architects[0], text)


async def test_owner_answer_stops_stale_architect(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    arch = architects[0]
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_ANSWER, {S.PAYLOAD_TEXT: ANSWER})
    arch_after = await store.queue.get_job(arch.id)
    assert arch_after.status == S.STATUS_STOPPED
    task_view = await store.epics.view(CLIENT, view["id"])
    assert task_view["tasks"][0]["architect_job_id"] is None


async def test_owner_resume_stops_stale_architect(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    arch = architects[0]
    assert arch.status == S.STATUS_QUEUED
    await store.epics.resume(view["id"])
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_RESUME, {})
    arch_after = await store.queue.get_job(arch.id)
    assert arch_after.status == S.STATUS_STOPPED
    task_view = await store.epics.view(CLIENT, view["id"])
    assert task_view["tasks"][0]["architect_job_id"] is None


async def test_architect_answer_params_have_epic_locked(store):
    await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    await store.epics.sync(job.id)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    arch = architects[0]
    assert arch.params[S.PARAM_EPIC_LOCKED] == ["*"]


async def test_architect_base_branch_uses_wip_if_exists(store):
    await submit(store, notes=NOTE)
    job = await claim(store)
    wip_ref = S.HEADS_REF_PREFIX + S.WIP_BRANCH_PREFIX + job.id
    base_sha = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    await git(store, "update-ref", wip_ref, base_sha)
    await ask_question(store, job.id, QUESTION)
    await store.epics.sync(job.id)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    assert architects[0].base_branch == S.WIP_BRANCH_PREFIX + job.id


async def test_architect_base_branch_uses_epic_branch_without_wip(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    await store.epics.sync(job.id)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    assert architects[0].base_branch == view["branch"]


async def test_owner_answer_on_stopped_architect_no_exception(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    arch = architects[0]
    await store.queue.post_from_client(CLIENT, arch.id, S.MSG_STOP, {})
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_ANSWER, {S.PAYLOAD_TEXT: ANSWER})
    task_view = await store.epics.view(CLIENT, view["id"])
    assert task_view["tasks"][0]["architect_job_id"] is None


async def test_owner_resume_on_stopped_architect_no_exception(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    arch = architects[0]
    await store.queue.post_from_client(CLIENT, arch.id, S.MSG_STOP, {})
    await store.epics.resume(view["id"])
    task_view = await store.epics.view(CLIENT, view["id"])
    assert task_view["tasks"][0]["architect_job_id"] != arch.id


async def test_crane_question_goes_to_owner_without_architect(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await store.queue.post_from_executor(
        job.id,
        S.MSG_QUESTION,
        {S.PAYLOAD_TEXT: QUESTION, S.PAYLOAD_CRANE: True},
        executor=EXECUTOR,
    )
    view2 = await store.epics.view(CLIENT, view["id"])
    assert view2["status"] == S.EPIC_WAITING_OWNER
    assert not await architect_jobs(store)
    inbox = await store.queue.inbox(CLIENT)
    waiting = [m for m in inbox if m.kind == S.MSG_EPIC_WAITING]
    assert len(waiting) == 1
    assert waiting[0].payload[S.PAYLOAD_TEXT] == QUESTION

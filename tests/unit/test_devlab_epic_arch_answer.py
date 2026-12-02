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
QUESTION_LATER = "как назвать переменную?"
QUESTION_LAST = "ещё какой вопрос?"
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


async def test_question_event_goes_to_architect_with_note(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await write_log(store, job.id, LOG_LINE)
    await ask_question(store, job.id, QUESTION)
    assert (await store.epics.view(CLIENT, view["id"]))["status"] == S.EPIC_RUNNING
    assert (await store.queue.get_job(job.id)).status == S.STATUS_WAITING_OWNER
    architects = await architect_jobs(store)
    assert len(architects) == 1
    arch = architects[0]
    assert arch.params[S.PARAM_PROFILE] == S.PROFILE_ARCHITECT_ANSWER
    assert arch.model == MODEL
    assert arch.base_branch == view["branch"]
    assert arch.params[S.PARAM_EPIC] == view["id"]
    assert NOTE in arch.task
    assert "заголовок 0" in arch.task
    assert "заголовок 1" in arch.task
    assert "# тело 0" in arch.task
    assert QUESTION in arch.task
    assert LOG_LINE in arch.task
    view = await store.epics.view(CLIENT, view["id"])
    assert [t["job_id"] for t in view["tasks"]] == [job.id, None]
    assert view["current"] == 0


async def test_architect_answer_resumes_question_job(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    await answer_architect(store, ANSWER_WITH_LABEL)
    assert (await store.queue.get_job(job.id)).status == S.STATUS_RUNNING
    messages = await store.queue.poll(job_id=job.id)
    answers = [m for m in messages if m.kind == S.MSG_ANSWER]
    assert len(answers) == 1
    assert answers[0].payload[S.PAYLOAD_TEXT] == ANSWER
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    assert view["question"] == ""
    await executor_finishes(store, job.id, name="f0.txt")
    view = await store.epics.view(CLIENT, view["id"])
    assert view["tasks"][0]["outcome"] == "done"
    assert view["tasks"][1]["job_id"] is not None


async def test_question_after_architect_limit_goes_to_client(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    await report_done(store, architects[0])
    await ask_question(store, job.id, QUESTION_LATER)
    architects = await architect_jobs(store)
    assert len(architects) == 2
    await report_done(store, architects[1])
    await ask_question(store, job.id, QUESTION_LAST)
    architects = await architect_jobs(store)
    assert len(architects) == 2
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    job = await store.queue.get_job(job.id)
    assert job.status == S.STATUS_WAITING_OWNER
    inbox = await store.queue.inbox(CLIENT)
    questions = [
        m for m in inbox if m.kind == S.MSG_QUESTION and m.payload[S.PAYLOAD_TEXT] == QUESTION_LAST
    ]
    assert len(questions) == 1


async def test_stop_event_goes_to_architect_with_note(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await write_log(store, job.id, LOG_LINE)
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    assert view["tasks"][0]["outcome"] == "stopped"
    assert view["tasks"][1]["job_id"] is None
    architects = await architect_jobs(store)
    assert len(architects) == 1
    arch = architects[0]
    assert arch.params[S.PARAM_PROFILE] == S.PROFILE_ARCHITECT_ANSWER
    assert arch.model == MODEL
    assert arch.base_branch == view["branch"]
    assert arch.params[S.PARAM_EPIC] == view["id"]
    assert NOTE in arch.task
    assert "заголовок 0" in arch.task
    assert "заголовок 1" in arch.task
    assert "# тело 0" in arch.task
    assert "остановлено" in arch.task
    assert LOG_LINE in arch.task


async def test_architect_answer_after_stop_waits_for_owner(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    await answer_architect(store)
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_WAITING_OWNER
    assert view["question"] == ANSWER
    inbox = await store.queue.inbox(CLIENT)
    waiting = [m for m in inbox if m.kind == S.MSG_EPIC_WAITING]
    assert len(waiting) == 1
    assert waiting[0].payload[S.PAYLOAD_TEXT] == ANSWER
    assert waiting[0].payload[S.PARAM_EPIC] == view["id"]


async def test_stop_after_architect_limit_waits_for_owner(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    architects = await architect_jobs(store)
    assert len(architects) == 1
    await report_done(store, architects[0])
    await store.epics.resume(view["id"])
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    architects = await architect_jobs(store)
    assert len(architects) == 2
    await report_done(store, architects[1])
    await store.epics.resume(view["id"])
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    architects = await architect_jobs(store)
    assert len(architects) == 2
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_WAITING_OWNER
    assert "остановлено" in view["question"]
    inbox = await store.queue.inbox(CLIENT)
    waiting = [
        m
        for m in inbox
        if m.kind == S.MSG_EPIC_WAITING and "остановлено" in m.payload[S.PAYLOAD_TEXT]
    ]
    assert len(waiting) == 1


async def test_failure_exhaustion_goes_to_architect_with_note(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await write_log(store, job.id, LOG_LINE)
    await fail(store, job)
    job = await claim(store)
    await fail(store, job)
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    assert view["tasks"][0]["outcome"] == "failed"
    assert view["tasks"][0]["failures"] == 2
    assert view["tasks"][1]["job_id"] is None
    architects = await architect_jobs(store)
    assert len(architects) == 1
    arch = architects[0]
    assert arch.params[S.PARAM_PROFILE] == S.PROFILE_ARCHITECT_ANSWER
    assert arch.model == MODEL
    assert arch.base_branch == view["branch"]
    assert arch.params[S.PARAM_EPIC] == view["id"]
    assert NOTE in arch.task
    assert "заголовок 0" in arch.task
    assert "заголовок 1" in arch.task
    assert "# тело 0" in arch.task
    assert "провал 2 раз подряд" in arch.task
    assert LOG_LINE in arch.task


async def test_architect_answer_after_failure_waits_for_owner(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await fail(store, job)
    job = await claim(store)
    await fail(store, job)
    await answer_architect(store)
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_WAITING_OWNER
    assert view["question"] == ANSWER
    inbox = await store.queue.inbox(CLIENT)
    waiting = [m for m in inbox if m.kind == S.MSG_EPIC_WAITING]
    assert len(waiting) == 1
    assert waiting[0].payload[S.PAYLOAD_TEXT] == ANSWER
    assert waiting[0].payload[S.PARAM_EPIC] == view["id"]


async def test_failure_after_architect_limit_waits_for_owner(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await fail(store, job)
    job = await claim(store)
    await fail(store, job)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    await report_done(store, architects[0])
    await store.epics.resume(view["id"])
    job = await claim(store)
    await fail(store, job)
    job = await claim(store)
    await fail(store, job)
    architects = await architect_jobs(store)
    assert len(architects) == 2
    await report_done(store, architects[1])
    await store.epics.resume(view["id"])
    job = await claim(store)
    await fail(store, job)
    job = await claim(store)
    await fail(store, job)
    architects = await architect_jobs(store)
    assert len(architects) == 2
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_WAITING_OWNER
    assert "провал 2 раз подряд" in view["question"]
    inbox = await store.queue.inbox(CLIENT)
    waiting = [
        m
        for m in inbox
        if m.kind == S.MSG_EPIC_WAITING and "провал 2 раз подряд" in m.payload[S.PAYLOAD_TEXT]
    ]
    assert len(waiting) == 1


async def test_merge_conflict_keeps_waiting_owner_without_architect(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    base = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    await git(
        store,
        "update-ref",
        S.HEADS_REF_PREFIX + view["branch"],
        await commit(store, base, "a.txt", "left"),
    )
    await executor_finishes(store, job.id, name="a.txt", parent=base, content="right")
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_WAITING_OWNER
    assert "слить" in view["question"]
    assert view["tasks"][1]["job_id"] is None
    assert not await architect_jobs(store)
    inbox = await store.queue.inbox(CLIENT)
    waiting = [m for m in inbox if m.kind == S.MSG_EPIC_WAITING]
    assert len(waiting) == 1
    assert "слить" in waiting[0].payload[S.PAYLOAD_TEXT]


async def test_epic_without_note_keeps_old_waiting_behaviour(store):
    view = await submit(store)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    assert not await architect_jobs(store)
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_WAITING_OWNER
    assert "остановлено" in view["question"]
    assert not await architect_jobs(store)
    await store.epics.resume(view["id"])
    job = await claim(store)
    await fail(store, job)
    job = await claim(store)
    await fail(store, job)
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_WAITING_OWNER
    assert "провал 2 раз подряд" in view["question"]
    assert not await architect_jobs(store)
    job = await store.queue.get_job(job.id)
    assert job.status == S.STATUS_FAILED

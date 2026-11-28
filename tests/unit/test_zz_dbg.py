from tests.unit.test_devlab_epic_arch_answer import *  # noqa


async def test_dbg(store):
    view = await submit(store, notes=NOTE)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    arch = await architect_jobs(store)
    print("ARCH:", [(a.id, a.status) for a in arch])
    await store.queue.post_from_executor(
        arch[0].id, S.MSG_DONE, {S.PAYLOAD_SUMMARY: ANSWER}, executor=EXECUTOR
    )
    j = await store.queue.get_job(job.id)
    print("TASK:", j.status)
    v = await store.epics.view(CLIENT, view["id"])
    print("EPIC:", v["status"], v["question"])

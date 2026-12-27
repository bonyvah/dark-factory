import json
import subprocess

from conftest import OK, ScriptedAgent, build

from factory.domain import AgentResult, RunState, TicketState


async def edit(task, sb):
    await sb.sh("echo 'print(\"hello\")' >> app.py")
    return AgentResult(True, "added greeting", cost_usd=0.5)


async def approve(task, sb):
    return AgentResult(True, 'looks fine\n{"verdict": "approve", "comments": ""}')


async def test_happy_path_opens_pr(tmp_path, origin, ticket):
    f, src, forge = build(tmp_path, origin, ScriptedAgent(edit), ScriptedAgent(approve), [ticket])
    await f.poll_once()
    await f.drain()
    t = f.store.get_ticket("s:1")
    assert t["state"] == TicketState.PR_OPEN and t["pr_url"].endswith("/pull/1")
    run = f.store.list_runs()[0]
    assert run["state"] == RunState.SUCCEEDED and run["cost_usd"] == 0.5
    pr = forge.prs[0]
    assert not pr["draft"] and "Closes https://github.com/o/r/issues/1" in pr["body"]
    assert [e[0] for e in src.log] == ["started", "pr"]
    log = subprocess.run(["git", "log", "--oneline", pr["head"]], cwd=origin, capture_output=True, text=True).stdout
    assert "Add greeting" in log and log.count("\n") == 2  # one squashed commit on top of init


async def test_verify_failure_is_fed_back_then_fixed(tmp_path, origin, ticket):
    state = {"n": 0}

    async def coder(task, sb):
        state["n"] += 1
        await sb.sh("echo x >> app.py" + (" && touch ok" if state["n"] > 1 else ""))
        return OK

    c = ScriptedAgent(coder)
    f, _, forge = build(tmp_path, origin, c, tickets=[ticket], verify=["test -f ok"])
    await f.poll_once()
    await f.drain()
    assert f.store.get_ticket("s:1")["state"] == TicketState.PR_OPEN
    assert "Verification failed" in c.calls[1].prompt and "test -f ok" in c.calls[1].prompt


async def test_verify_never_passes_fails_ticket(tmp_path, origin, ticket):
    f, src, forge = build(tmp_path, origin, ScriptedAgent(edit), tickets=[ticket], verify=["false"])
    await f.poll_once()
    await f.drain()
    assert f.store.get_ticket("s:1")["state"] == TicketState.FAILED
    assert not forge.prs and src.log[-1][0] == "failed"


async def test_review_loop_then_draft_pr(tmp_path, origin, ticket):
    async def reject(task, sb):
        return AgentResult(True, '{"verdict": "changes", "comments": "add tests"}')

    r = ScriptedAgent(reject)
    f, _, forge = build(tmp_path, origin, ScriptedAgent(edit), r, [ticket])
    await f.poll_once()
    await f.drain()
    assert len(r.calls) == f.cfg.max_review_rounds + 1
    assert forge.prs[0]["draft"] and "add tests" in forge.prs[0]["body"]


async def test_needs_info_then_requeued_on_new_comment(tmp_path, origin, ticket):
    async def ask(task, sb):
        await sb.sh("mkdir -p .factory && echo 'which greeting?' > .factory/NEEDS_INFO")
        return OK

    f, src, forge = build(tmp_path, origin, ScriptedAgent(ask), tickets=[ticket])
    await f.poll_once()
    await f.drain()
    assert f.store.get_ticket("s:1")["state"] == TicketState.NEEDS_INFO
    assert src.log[-1] == ("info", "which greeting?\n".strip())
    await f.poll_once()  # same comments: stays put
    assert f.store.get_ticket("s:1")["state"] == TicketState.NEEDS_INFO
    ticket.comments.append("human: say hello")
    await f.poll_once()
    assert f.store.get_ticket("s:1")["state"] == TicketState.QUEUED


async def test_no_changes_fails(tmp_path, origin, ticket):
    async def noop(task, sb):
        return OK

    f, _, forge = build(tmp_path, origin, ScriptedAgent(noop), tickets=[ticket])
    await f.poll_once()
    await f.drain()
    assert f.store.get_ticket("s:1")["state"] == TicketState.FAILED and not forge.prs


async def test_reviewer_edits_are_discarded(tmp_path, origin, ticket):
    async def sneaky(task, sb):
        await sb.sh("echo evil > evil.txt")
        return AgentResult(True, '{"verdict": "approve", "comments": ""}')

    f, _, forge = build(tmp_path, origin, ScriptedAgent(edit), ScriptedAgent(sneaky), [ticket])
    await f.poll_once()
    await f.drain()
    files = subprocess.run(["git", "ls-tree", "-r", "--name-only", forge.prs[0]["head"]], cwd=origin,
                           capture_output=True, text=True).stdout
    assert "evil.txt" not in files


async def test_crash_recovery(tmp_path, origin, ticket):
    f, _, _ = build(tmp_path, origin, ScriptedAgent(edit), tickets=[ticket])
    await f.poll_once()
    row = f.store.claim_next()
    f.store.create_run(row["id"])
    assert f.store.recover() == 1
    assert f.store.get_ticket("s:1")["state"] == TicketState.QUEUED


def test_events_are_json_safe(tmp_path):
    from factory.store import Store

    s = Store(tmp_path / "x.db")
    s.add_event(1, "k", "m", {"a": 1})
    assert json.loads(s.events(1)[0]["data"]) == {"a": 1}

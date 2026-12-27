from pathlib import Path

import httpx
import pytest
from conftest import OK, ScriptedAgent, build
from fastapi.testclient import TestClient

from factory import config
from factory.agents.openai_api import OpenAIAgent
from factory.domain import AgentTask
from factory.sandbox import LocalSandbox
from factory.web.app import create_app


def test_example_config_valid():
    cfg = config.load(Path(__file__).parent.parent / "factory.example.yaml")
    assert cfg.roles["coder"].provider == "claude"


def test_config_rejects_unknown_provider():
    with pytest.raises(ValueError):
        config.Config.model_validate({
            "providers": {}, "roles": {"coder": {"provider": "x", "model": "m"}}, "targets": {}, "sources": []})


async def test_openai_agent_tool_loop(tmp_path, monkeypatch):
    replies = iter([
        {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "write_file", "arguments": '{"path":"a/b.txt","content":"hi"}'}}]}}],
         "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
        {"choices": [{"message": {"role": "assistant", "content": "done"}}], "usage": {"prompt_tokens": 7, "completion_tokens": 1}},
    ])
    seen = []

    def handler(req):
        seen.append(req.headers.get("authorization"))
        return httpx.Response(200, json=next(replies))

    real = httpx.AsyncClient
    monkeypatch.setattr("factory.agents.openai_api.httpx.AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("K", "secret")
    res = await OpenAIAgent("http://m/v1", "K").run(AgentTask("go", "m"), LocalSandbox(tmp_path), lambda *a, **k: None)
    assert res.ok and res.final_message == "done" and (tmp_path / "a/b.txt").read_text() == "hi"
    assert res.input_tokens == 12 and seen[0] == "Bearer secret"


async def test_dashboard_smoke_and_retry(tmp_path, origin, ticket):
    f, _, _ = build(tmp_path, origin, ScriptedAgent(lambda *a: OK), tickets=[ticket])
    await f.poll_once()
    c = TestClient(create_app(f))
    r = c.get("/")
    assert r.status_code == 200 and "Add greeting" in r.text
    assert c.post("/tickets/skip", data={"id": "s:1"}, follow_redirects=False).status_code == 303
    assert f.store.get_ticket("s:1")["state"] == "skipped"
    c.post("/tickets/retry", data={"id": "s:1"})
    assert f.store.get_ticket("s:1")["state"] == "queued"
    assert c.get("/api/tickets").json()[0]["id"] == "s:1"


async def test_dashboard_password(tmp_path, origin, monkeypatch):
    f, _, _ = build(tmp_path, origin, ScriptedAgent(lambda *a: OK))
    monkeypatch.setenv("FACTORY_DASHBOARD_PASSWORD", "pw")
    c = TestClient(create_app(f))
    assert c.get("/").status_code == 401
    assert c.get("/", auth=("u", "pw")).status_code == 200

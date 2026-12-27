import httpx

from factory.config import GithubSource, JiraSource
from factory.prompts import parse_verdict
from factory.sources.github import GithubIssues
from factory.sources.jira import Jira, adf_text


async def test_github_fetch_skips_prs_and_reads_comments():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/repos/o/r/issues":
            assert req.url.params["labels"] == "factory"
            return httpx.Response(200, json=[
                {"number": 1, "title": "t", "body": None, "html_url": "u", "labels": [{"name": "factory"}],
                 "comments": 1, "comments_url": "https://api.github.com/c"},
                {"number": 2, "title": "pr", "pull_request": {}, "labels": []}])
        return httpx.Response(200, json=[{"user": {"login": "bob"}, "body": "hi"}])

    cfg = GithubSource(type="github", name="g", target="t", repo="o/r")
    ts = await GithubIssues(cfg, "tok", httpx.MockTransport(handler)).fetch()
    assert [t.key for t in ts] == ["1"] and ts[0].comments == ["bob: hi"] and ts[0].body == ""


async def test_jira_fetch_and_transition():
    posted = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/rest/api/3/search/jql":
            return httpx.Response(200, json={"issues": [{"key": "K-1", "fields": {
                "summary": "s", "labels": ["factory"],
                "description": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "do it"}]}]},
                "comment": {"comments": [{"author": {"displayName": "Ann"}, "body": {"type": "doc", "content": [
                    {"type": "paragraph", "content": [{"type": "text", "text": "ok"}]}]}}]}}}]})
        if req.url.path.endswith("/transitions") and req.method == "GET":
            return httpx.Response(200, json={"transitions": [{"id": "31", "name": "In Review"}]})
        posted.append((req.url.path, req.content))
        return httpx.Response(201, json={})

    cfg = JiraSource(type="jira", name="j", target="t", base_url="https://x.atlassian.net", jql="x",
                     transitions={"pr_open": "in review"})
    j = Jira(cfg, "e", "t", httpx.MockTransport(handler))
    [t] = await j.fetch()
    assert t.key == "K-1" and t.body == "do it" and t.comments == ["Ann: ok"] and t.url.endswith("/browse/K-1")
    await j.on_pr_open(t, "https://pr")
    assert any(p.endswith("/transitions") and b'"31"' in b for p, b in posted)


def test_adf_text_handles_none():
    assert adf_text(None) == ""


def test_parse_verdict():
    assert parse_verdict('x\n{"verdict": "approve", "comments": ""}') == (True, "")
    assert parse_verdict('{"verdict": "changes", "comments": "fix"}') == (False, "fix")
    assert parse_verdict("no json") is None

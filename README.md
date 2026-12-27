# dark-factory

Autonomous ticket-to-PR agent. It polls GitHub Issues and Jira, works each ticket in a throwaway Docker sandbox, runs your checks, has a second model review the diff, then opens a pull request and reports back on the ticket. A human merges. It never merges itself.

It is self-hosted and does not use GitHub Actions. It runs as one Compose service on any machine with Docker.

```
tickets (GitHub / Jira) -> queue (SQLite) -> clone -> sandbox
   coder agent -> verify commands -> reviewer agent -> push branch -> PR + ticket comment
```

## Model providers

Any provider can fill either role (`coder`, `reviewer`), and you can mix them.

| `type` | Backend | Auth |
|---|---|---|
| `claude-cli` | Claude Code headless | Claude Pro/Max subscription token (`claude setup-token`) or `ANTHROPIC_API_KEY` |
| `codex-cli` | Codex CLI `exec` | `OPENAI_API_KEY`, or a ChatGPT login via a mounted auth dir |
| `openai` | Built-in tool loop over `/chat/completions` | API key; set `base_url` for OpenAI-compatible servers (Ollama, vLLM, OpenRouter, Azure...) |

The CLI providers run inside the sandbox with their own tools. The `openai` provider uses `bash`, `read_file` and `write_file` tools executed in the sandbox. Adding a backend means implementing `AgentRunner.run` in `src/factory/agents/`.

## Quick start

```bash
uv sync
cp factory.example.yaml factory.yaml        # edit targets, sources, roles
cp .env.example .env                        # tokens and DATA_DIR
make sandbox-image                          # toolchains + claude + codex CLIs
set -a; . ./.env; set +a
uv run factory doctor                       # checks tokens, docker, image
uv run factory once                         # poll once, work the queue, exit
make up                                     # or run as a daemon with dashboard
```

Label an issue `factory` (or match your Jira JQL) and it enters the queue. Dashboard: http://127.0.0.1:8787 with queue, runs, live event log, cost, and retry / skip / cancel.

## Lifecycle of a ticket

`queued -> running -> pr_open`, or `needs_info` (agent wrote `.factory/NEEDS_INFO`; the question is posted on the ticket and a new human comment re-queues it), or `failed` (retry from the dashboard or `factory retry <id>`).

- Verify commands that fail are fed back to the coder, up to `max_fix_rounds`, then the run fails.
- If the reviewer still requests changes after `max_review_rounds`, the PR opens as a draft with the open comments in its body.
- Reviewer edits are discarded; the reviewer cannot change code.
- After a crash, interrupted runs are re-queued on startup.

## Security model

- Ticket text is untrusted and fenced in prompts, but prompt injection is possible. The sandbox is the boundary: no capabilities, memory and CPU limits, no Docker socket, only the repo checked out.
- The GitHub token never enters the sandbox. Cloning and pushing happen on the host with a per-command header that is not written to `.git/config`.
- Provider credentials (`env`, `mounts`) are visible to the agent inside the sandbox. Use a dedicated subscription token or a spend-limited API key.
- The sandbox has network access (the model APIs need it), so an injected agent could exfiltrate the repo or the provider credential. Use `sandbox.network` with a restricted Docker network if that matters.
- `sandbox.mode: local` runs agents on the host with no isolation. Use it only on a disposable machine.
- The factory container mounts the Docker socket, which is root-equivalent on the host. The dashboard binds to localhost; set `FACTORY_DASHBOARD_PASSWORD` before exposing it.
- Use a fine-grained GitHub PAT limited to the target repos (contents and pull requests write, issues write for comments).

## Layout

```
src/factory/
  config.py     YAML schema          store.py      SQLite state
  sources/      github.py, jira.py   forge.py      opens PRs
  agents/       claude_cli, codex_cli, openai_api
  sandbox.py    Docker / local exec  pipeline.py   one ticket -> PR
  worker.py     poll + queue loop    web/          dashboard
```

## Adding a ticket source

Subclass `sources.base.Source`: `fetch()` returns normalised `Ticket`s; the `on_*` hooks write status back. Register it in `sources/__init__.py` and the config union.

## Development

```bash
make test    # pipeline end-to-end against a local git origin, sources, agents, dashboard
make lint
```

## Limits

- PRs open on GitHub only; Jira and GitHub Issues are the sources.
- No auto-merge by design.
- One target repo per ticket source.
- Per-run cost is reported only when the provider reports it (Claude CLI does; Codex and raw API runs show token counts in events only).

# Job sandbox: toolchains plus both agent CLIs. Extend FROM this for repo-specific stacks.
FROM node:24-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git python3 python3-venv python3-pip curl ca-certificates jq make \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/
RUN npm install -g @anthropic-ai/claude-code @openai/codex pnpm
RUN mkdir -p /home/factory && chmod 777 /home/factory
ENV HOME=/home/factory UV_CACHE_DIR=/tmp/uv npm_config_cache=/tmp/npm
WORKDIR /work

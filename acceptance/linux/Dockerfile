# The Linux system run.sh tests on: Debian, Git, uv, Claude Code and a normal user.
# The build context holds only this file, pyproject.toml and uv.lock (run.sh makes it).
FROM debian:trixie-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.10.7 /uv /uvx /usr/local/bin/

RUN useradd --create-home --shell /bin/bash dev
USER dev
WORKDIR /home/dev
ENV LANG=C.UTF-8 PATH=/home/dev/.local/bin:/usr/local/bin:/usr/bin:/bin DISABLE_AUTOUPDATER=1

ARG CLAUDE_VERSION=2.1.347
RUN curl -fsSL https://claude.ai/install.sh | bash -s -- "$CLAUDE_VERSION" && claude --version
RUN uv python install 3.13

# fills uv's cache with the locked packages, so a run does not download them again
COPY --chown=dev pyproject.toml uv.lock deps/
RUN uv sync --frozen --no-install-project --project deps && rm -rf deps

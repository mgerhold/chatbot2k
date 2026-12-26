# The built frontend files in static/ are committed (the CI frontend job checks they are up to date),
# so the image uses them as they are and needs no Node build stage.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    locales \
 && sed -i 's/# en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/' /etc/locale.gen \
 && locale-gen \
 && rm -rf /var/lib/apt/lists/*

ENV LANG=en_US.UTF-8
ENV LC_ALL=en_US.UTF-8
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV UV_TOOL_BIN_DIR=/usr/local/bin

WORKDIR /app
COPY . .
RUN chmod +x /app/entrypoint.sh

# Create venv and install deps + the project
RUN uv sync --frozen --no-dev

ENTRYPOINT ["/app/entrypoint.sh"]

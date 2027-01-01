# The built frontend files in static/ are committed (the CI frontend job checks they are up to date),
# so the image uses them as they are and needs no Node build stage.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

# ffprobe (from ffmpeg) measures the length of uploaded videos (#683).
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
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

# The app listens on port 8080 (see entrypoint.sh). The image has no curl, so the check uses Python's urllib; it fails
# on a connection error and on any status other than 200 (urlopen raises for 503). The start period covers the
# migrations that entrypoint.sh runs before the app starts.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["/app/.venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"]

ENTRYPOINT ["/app/entrypoint.sh"]

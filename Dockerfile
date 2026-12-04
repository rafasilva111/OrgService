FROM python:3.12-slim

# uv is installed from PyPI so the build does not depend on ghcr.io access.
ARG UV_VERSION=0.12.5
RUN pip install --no-cache-dir "uv==${UV_VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# libgl1 and libglib2.0-0: OpenCV, used by RapidOCR (services/ocr_service) when
# automatic steps read scanned documents.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Runtime dependencies only, resolved from uv.lock. The Django project itself is
# not installed into the image (--no-install-project); it runs from /app. The
# services/ workspace members are installed here, so their sources come first.
COPY pyproject.toml uv.lock ./
COPY services/file_reader_service ./services/file_reader_service
COPY services/ocr_service ./services/ocr_service
COPY services/file_writer_service ./services/file_writer_service
RUN uv sync --locked --no-dev --no-install-project

COPY . .

# Run as a non-privileged user (defense in depth).
RUN useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# No CMD: with no command the entrypoint starts the server for $ENVIRONMENT.
ENTRYPOINT ["/app/docker-entrypoint.sh"]

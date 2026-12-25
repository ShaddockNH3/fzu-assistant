FROM python:3.12-slim

ARG INSTALL_LIBREOFFICE=0
ARG PYPI_MIRROR=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

RUN if [ "$INSTALL_LIBREOFFICE" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends libreoffice-writer && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app/backend

COPY pyproject.toml uv.lock ./
RUN if [ -n "$PYPI_MIRROR" ]; then \
      uv export --frozen --no-dev --no-hashes --no-emit-project -o /tmp/requirements.txt && \
      uv venv .venv && \
      uv pip install --python .venv/bin/python --default-index "$PYPI_MIRROR" -r /tmp/requirements.txt && \
      rm -f /tmp/requirements.txt; \
    else \
      uv sync --frozen --no-dev; \
    fi

COPY app ./app
COPY configs ./configs

EXPOSE 8008

CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8008"]

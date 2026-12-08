# Build the virtual environment with uv, then copy only it onto a clean slim image (no uv, no build tools).
FROM python:3.12-slim AS build
RUN pip install --no-cache-dir uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --extra server --no-install-project --no-dev

COPY src ./src
RUN uv sync --frozen --extra server --no-dev --no-editable

FROM python:3.12-slim
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH
WORKDIR /app
EXPOSE 8000
CMD ["voxwire", "serve", "--host", "0.0.0.0", "--port", "8000"]

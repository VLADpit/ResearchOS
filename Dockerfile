FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1

# Install uv for dependency management
RUN pip install --no-cache-dir uv

# Copy dependency files first for better layer caching
COPY pyproject.toml uv.lock ./

# Sync production dependencies only
RUN uv sync --frozen --no-dev

# Copy application source
COPY src ./src
COPY alembic ./alembic
COPY alembic.ini ./

EXPOSE 8000

# Run the console script entry point
CMD ["uv", "run", "researchos"]
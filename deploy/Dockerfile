FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
# Build with --build-arg EXTRAS="[anthropic]" to include the optional Anthropic provider.
ARG EXTRAS=""
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install ".${EXTRAS}" \
    && useradd --create-home --uid 10001 appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /data

USER appuser
WORKDIR /data
ENV DATABASE_PATH=/data/taskscribe.sqlite3 \
    REPORTS_DIR=/data/reports \
    CONVENTIONS_PATH=/data/conventions.md \
    GLOSSARY_PATH=/data/glossary.txt

ENTRYPOINT ["taskscribe"]
CMD ["run"]

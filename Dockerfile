FROM python:3.14-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl git make ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://deb.nodesource.com/setup_26.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g pnpm@12.11.2 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --all-extras --no-dev

COPY . .

RUN uv sync --frozen --all-extras

RUN make -n start >/dev/null && uv run python -c "import incident_agent.http" && node --version && pnpm --version

# incident-lab app dependencies: vendored manifest + lockfile, store seeded at
# build time so the app copy installs offline (contract: APP_PNPM_STORE).
COPY vendor/incident-lab/package.json vendor/incident-lab/pnpm-lock.yaml /opt/incident-manifest/
RUN mkdir -p /opt/incident-pnpm-store \
    && cd /opt/incident-manifest \
    && pnpm install --frozen-lockfile --ignore-scripts --store-dir /opt/incident-pnpm-store

ENV APP_PNPM_STORE=/opt/incident-pnpm-store

EXPOSE 8080

HEALTHCHECK --interval=5s --timeout=3s --start-period=15s --retries=12 CMD curl -f http://localhost:${PORT:-8080}/health || exit 1

CMD ["make", "start"]

# atlas/Dockerfile (Phase 7, B3): ONE image for atlas-api and atlas-worker.
#   atlas-api     the default command (uvicorn, port 8000)
#   atlas-worker  a scheduled Container Apps Job overrides the command: python -m atlas.api.worker --drain
#
# Build from the REPO ROOT (the settings import tools/envconfig.py; the knowledge tools read knowledge/):
#   docker build -f atlas/Dockerfile -t atlas:dev .
# atlas/Dockerfile.dockerignore decides what the build may see: atlas/, tools/envconfig.py and
# knowledge/ only. Never .env files (settings come from the Container App), never incidents/.

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Microsoft ODBC Driver 18 for SQL Server (pyodbc -> atlas_reader on the VM), as Microsoft's
# Debian instructions give it: the repository package for Debian 12 (bookworm), then the driver.
# libgssapi-krb5-2: the driver links it but its package doesn't declare it (Microsoft's note).
# curl is only needed to fetch the repository package, so it's removed again.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates \
 && curl -fsSLO https://packages.microsoft.com/config/debian/12/packages-microsoft-prod.deb \
 && dpkg -i packages-microsoft-prod.deb \
 && rm packages-microsoft-prod.deb \
 && apt-get update \
 && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 libgssapi-krb5-2 \
 && apt-get purge -y curl \
 && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# The packages first, on their own layer: rebuilt only when requirements.txt changes.
COPY atlas/requirements.txt atlas/requirements.txt
RUN pip install --no-cache-dir -r atlas/requirements.txt

COPY tools/envconfig.py tools/envconfig.py
# The ETL's own contract checks: vendor_contract_check runs exactly what the ETL runs (one source).
# Missing until 2026-12-12: "No module named 'contract'" in production.
COPY server/etl/contract.py server/etl/contract.py
COPY knowledge/ knowledge/
COPY atlas/ atlas/

# A user without privileges; it may write only the tool audit (atlas/.audit).
RUN useradd --create-home --uid 10001 atlas \
 && mkdir -p atlas/.audit \
 && chown atlas atlas/.audit
USER atlas

# Settings come from the Container App (environment variables and secrets), never a file.
# ATLAS_ENVIRONMENT=prod so a forgotten setting gets production's defaults (Entra webhook auth),
# not local ones; override it to run the image locally.
ENV LOAD_ROOT_ENV=false \
    ATLAS_ENVIRONMENT=prod

EXPOSE 8000
# --no-access-log: the access log prints full URLs, and the webhook's fallback token is in its URL.
CMD ["uvicorn", "--factory", "atlas.api.app:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

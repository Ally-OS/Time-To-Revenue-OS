FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS frontend
WORKDIR /build
COPY release.tar .
RUN tar -xf release.tar dashboard/frontend
WORKDIR /build/dashboard/frontend
RUN npm ci && npm run build

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/core
COPY release.tar .
RUN tar -xf release.tar scripts/core_deploy tools/aos_paths.py dashboard/backend/requirements-core.lock \
    && pip install --no-cache-dir --require-hashes -r dashboard/backend/requirements-core.lock \
    && pip check
COPY --from=frontend /build/dashboard/frontend/dist /opt/core/ui
ENTRYPOINT ["/bin/sh", "/opt/core/scripts/core_deploy/container.sh"]

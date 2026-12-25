# CPU operator and Harbor orchestration. Model compute remains a separate service.
ARG DOCKER_LIBRARY=docker.io/library
# Optional host listener, extracted from the signed-off release by the operator.
# It never runs in the application container. Keep its source allowlist narrow.
FROM ${DOCKER_LIBRARY}/golang:1.26.12-bookworm@sha256:d82c8c8dab5c865232fec0667bc1d1e7796800739ec1cac0c9ba88dd744adeb0 AS handoff
WORKDIR /build
COPY backend/cmd/studio-handoff/main.go .
RUN CGO_ENABLED=0 GOTOOLCHAIN=local GOPROXY=off go build -trimpath -buildvcs=false -ldflags="-s -w -buildid=" -o /studio-handoff main.go

FROM ${DOCKER_LIBRARY}/node:24-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS studio
WORKDIR /build/packages/studio
COPY packages/studio/package.json packages/studio/package-lock.json packages/studio/.npmrc ./
RUN npm ci --ignore-scripts
COPY packages/studio ./
# Writes the static build to /build/src/faraday_compute/studio.
RUN npm run build

FROM ${DOCKER_LIBRARY}/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
WORKDIR /app
COPY deploy/install-kubectl.py /tmp/install-kubectl.py
RUN python /tmp/install-kubectl.py && rm /tmp/install-kubectl.py
RUN pip install --no-cache-dir uv==0.9.18
COPY pyproject.toml uv.lock README.md LICENSE hatch_build.py ./
COPY src ./src
COPY --from=studio /build/src/faraday_compute/studio ./src/faraday_compute/studio
RUN uv sync --locked --extra harbor --extra aws --extra billing --extra mcp --no-dev --no-editable && uv cache clean && \
    mkdir /data /backups && chown 10000:10000 /data /backups && chmod 700 /data /backups
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    PATH="/app/.venv/bin:$PATH" \
    FARADAY_DATA_DIR=/data FARADAY_APPLY_ENABLED=false \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp \
    UV_OFFLINE=1 DO_NOT_TRACK=1 HARBOR_TELEMETRY=off \
    FARADAY_WORKFLOW_ENGINE=harbor
COPY --from=handoff /studio-handoff /usr/local/bin/studio-handoff
USER 10000:10000
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-m", "faraday_compute.health_probe", "--live"]
ENTRYPOINT ["faraday"]
CMD ["host", "run"]

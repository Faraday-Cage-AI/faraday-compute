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

FROM ${DOCKER_LIBRARY}/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS python-base

# Build the environment without the application. The release builder starts
# cold, so a cache hit on the builder cannot be required for reuse on the host.
FROM python-base AS dependencies
WORKDIR /app
COPY deploy/install-kubectl.py /tmp/install-kubectl.py
RUN python /tmp/install-kubectl.py && pip install --no-cache-dir uv==0.9.18
COPY pyproject.toml uv.lock ./
# Preserve symlinks, scripts and the absolute venv path. Normalize mtimes,
# including directories, before exporting a layer from a fresh build.
RUN UV_LINK_MODE=copy uv sync --locked --extra harbor --extra aws --extra billing --extra mcp \
        --no-install-project --no-dev --no-editable && \
    mkdir -p /runtime/app /runtime/usr/local/bin && \
    mv .venv /runtime/app/ && \
    cp /usr/local/bin/kubectl /usr/local/bin/uv /usr/local/bin/uvx /runtime/usr/local/bin/ && \
    find /runtime -exec touch -h -d @946684800 {} +

FROM python-base AS operator-base
COPY --from=dependencies /runtime/ /
WORKDIR /app

FROM operator-base AS package
COPY pyproject.toml uv.lock README.md LICENSE hatch_build.py ./
COPY src ./src
COPY --from=studio /build/src/faraday_compute/studio ./src/faraday_compute/studio
COPY --from=handoff /studio-handoff /fixed/usr/local/bin/studio-handoff
# Install only the project wheel into an overlay. Its generated entry points
# use the same interpreter as the final image. Keep large local media assets
# separate so an API or UI edit does not require downloading them again.
RUN uv build --wheel --out-dir /wheels && \
    uv pip install --offline --no-deps --python /app/.venv/bin/python \
        --prefix /release/app/.venv /wheels/*.whl && \
    site=$(/app/.venv/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))') && \
    studio="$site/faraday_compute/studio" && \
    test -s "/release$studio/200.html" && \
    mkdir -p "/fixed$studio" && \
    mv "/release$studio/media" "/fixed$studio/" && \
    install -d -o 10000 -g 10000 -m 700 /fixed/data /fixed/backups && \
    find /fixed -exec touch -h -d @946684800 {} +

# The read-only runtime can load validated caches but cannot build its own.
# Compile just the modules imported on the way to a usable Studio operator.
COPY deploy/compile_operator.py /tmp/compile_operator.py
# bootstrap.sh also supports plain docker build without the Buildx plugin.
RUN AWS_EC2_METADATA_DISABLED=true DO_NOT_TRACK=1 HARBOR_TELEMETRY=off \
    /app/.venv/bin/python -I -B /tmp/compile_operator.py && \
    find /bytecode -exec touch -h -d @946684800 {} +

FROM operator-base AS operator
COPY --from=package /fixed/ /
COPY --from=package /bytecode/ /
COPY --from=package /release/ /
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    PATH="/app/.venv/bin:$PATH" \
    FARADAY_DATA_DIR=/data FARADAY_APPLY_ENABLED=false \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp \
    UV_OFFLINE=1 DO_NOT_TRACK=1 HARBOR_TELEMETRY=off \
    FARADAY_WORKFLOW_ENGINE=harbor
USER 10000:10000
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-m", "faraday_compute.health_probe", "--live"]
ENTRYPOINT ["faraday"]
CMD ["host", "run"]

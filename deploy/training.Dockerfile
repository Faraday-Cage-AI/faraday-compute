# Build inside the customer's approved build environment. Push to their private registry.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
WORKDIR /app
RUN pip install --no-cache-dir uv==0.9.18
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --extra training --no-dev
ENV PATH="/app/.venv/bin:$PATH" \
    HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    USE_HUB_KERNELS=0 DO_NOT_TRACK=1 HOME=/tmp
USER 10000:10000
ENTRYPOINT ["python", "-m", "faraday_compute.training"]

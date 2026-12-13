# For merged weights using the eager PyTorch worker. Use the digest of the
# reviewed linux/amd64 training runtime. No dependency resolution at serving time.
ARG TRAINING_IMAGE
FROM ${TRAINING_IMAGE} AS split
USER 0:0
WORKDIR /app/.venv/lib/python3.12/site-packages
# Keep the full CUDA runtime and the exact versions of torch and transformers.
# Exclude training, data preparation and compilation. Split the largest
# directories so the registry can transfer them independently.
RUN set -eu; \
    test -d nvidia/cu13; test -d nvidia/cudnn; \
    rm -rf triton triton-*.dist-info datasets datasets-*.dist-info \
        trl trl-*.dist-info peft peft-*.dist-info pyarrow pyarrow-*.dist-info \
        pandas pandas-*.dist-info; \
    mv nvidia/cu13 /cu13; mv nvidia/cudnn /cudnn; \
    mv nvidia /nvidia; mv torch /torch; \
    mv /cu13/lib/libcublasLt.so.13 /libcublasLt.so.13; \
    mv /torch/lib/libtorch_cuda.so /libtorch_cuda.so

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 \
    HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    USE_HUB_KERNELS=0 DO_NOT_TRACK=1 HOME=/tmp
ARG SITE=/app/.venv/lib/python3.12/site-packages
COPY --from=split /usr/lib/x86_64-linux-gnu/libstdc++.so.6 /usr/lib/x86_64-linux-gnu/libstdc++.so.6
COPY --from=split /cu13 ${SITE}/nvidia/cu13/
COPY --from=split /cudnn ${SITE}/nvidia/cudnn/
COPY --from=split /torch ${SITE}/torch/
COPY --from=split /libcublasLt.so.13 ${SITE}/nvidia/cu13/lib/
COPY --from=split /libtorch_cuda.so ${SITE}/torch/lib/
COPY --from=split /nvidia ${SITE}/nvidia/
COPY --from=split /app/.venv /app/.venv/
COPY src ./src
RUN chmod -R a+rX /app/src
# The worker installs network isolation and drops to UID 10000 before loading.
USER 0:0
ENTRYPOINT ["python", "-m", "faraday_compute.sagemaker_worker"]

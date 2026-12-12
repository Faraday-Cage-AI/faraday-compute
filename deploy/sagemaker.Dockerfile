# Build the reviewed training image first, then supply its immutable digest here.
# AWS supplies `serve`; this image implements only SageMaker inference.
ARG TRAINING_IMAGE
FROM ${TRAINING_IMAGE}
WORKDIR /app
COPY src ./src
ENV HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    USE_HUB_KERNELS=0 DO_NOT_TRACK=1 HOME=/tmp PYTHONPATH=/app/src
# SageMaker starts with root; the fixed entrypoint checks for credential material,
# installs the kernel socket restriction, and drops to UID/GID 10000 before any
# artifact/model/runtime load. Exported artifacts must be readable by that UID.
USER 0:0
ENTRYPOINT ["python", "-m", "faraday_compute.sagemaker_worker"]

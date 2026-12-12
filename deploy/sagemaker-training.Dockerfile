# Use the reviewed, digest-pinned training runtime from this source revision.
ARG TRAINING_IMAGE
FROM ${TRAINING_IMAGE}
WORKDIR /app
COPY src ./src
ENV HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    USE_HUB_KERNELS=0 DO_NOT_TRACK=1 HOME=/tmp PYTHONPATH=/app/src
# SageMaker's writable output mount starts owned by root. The fixed worker sets
# output ownership and drops to UID 10000 before importing Torch or model data.
USER 0:0
ENTRYPOINT ["python", "-m", "faraday_compute.sagemaker_training"]

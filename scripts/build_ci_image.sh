#!/usr/bin/env bash
# Both Dockerfiles pin Docker Official Images by SHA-256. Only the registry changes.
set -euo pipefail
log=$(mktemp)
trap 'rm -f "$log"' EXIT

if docker build --progress=plain --build-arg DOCKER_LIBRARY=public.ecr.aws/docker/library "$@" 2>&1 | tee "$log"; then
  exit 0
fi

# Never mask compilation, test or authentication failures. Retry only a rate-limited
# pull of the pinned base images, once, from the original registry.
if ! grep -Eq 'https://public\.ecr\.aws/v2/docker/library/(python|node|golang)/manifests/sha256:[0-9a-f]+.*429' "$log"; then
  exit 1
fi
echo 'ECR rate-limited the base manifest. Retrying the same digest on Docker Hub.'
docker build --progress=plain --build-arg DOCKER_LIBRARY=docker.io/library "$@"

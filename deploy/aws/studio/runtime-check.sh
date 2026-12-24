install -m 444 /opt/faraday-compute/source/deploy/aws/studio/runtime_check.py \
  /etc/faraday-compute/runtime_check.py
cat > /usr/local/sbin/faraday-check-runtime <<'CHECK'
#!/bin/bash
set -euo pipefail
cd /etc/faraday-compute
exec /usr/bin/docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,size=32m,mode=1777 \
  -v /etc/faraday-compute/runtime_check.py:/run/runtime_check.py:ro \
  -v /etc/faraday-compute/database-url:/run/database-url:ro \
  --entrypoint python 'faraday-compute:${SourceCommit}' \
  -I /run/runtime_check.py '${DatabaseHost}'
CHECK
chmod 700 /usr/local/sbin/faraday-check-runtime
install -d -m 755 /etc/systemd/system/faraday-compute.service.d
cat >/etc/systemd/system/faraday-compute.service.d/runtime.conf <<'UNIT'
[Service]
ExecStartPre=/usr/local/sbin/faraday-check-runtime
UNIT

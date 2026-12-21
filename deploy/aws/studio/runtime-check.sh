# Private RDS provisioning. The plan pins the regional trust bundle and endpoint.
fc_ca=/etc/faraday-compute/rds/${AWS::Region}-bundle.pem
curl --proto '=https' --fail --silent --show-error --max-time 45 \
  'https://truststore.pki.rds.amazonaws.com/${AWS::Region}/${AWS::Region}-bundle.pem' -o "$fc_ca"
printf '%s  %s\n' '${BundleSha256}' "$fc_ca" | sha256sum --check
chmod 444 "$fc_ca"
install -m 444 /opt/faraday-compute/source/deploy/aws/studio/runtime_check.py \
  /etc/faraday-compute/runtime_check.py
cat > /usr/local/sbin/faraday-check-runtime <<'CHECK'
#!/bin/bash
set -euo pipefail
cd /etc/faraday-compute
printf '%s  %s\n' '${BundleSha256}' 'rds/${AWS::Region}-bundle.pem' | sha256sum --check
exec /usr/bin/docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,size=32m,mode=1777 \
  -v /etc/faraday-compute/runtime_check.py:/run/runtime_check.py:ro \
  -v /etc/faraday-compute/database-url:/run/database-url:ro \
  -v /etc/faraday-compute/rds:/etc/faraday/rds:ro \
  --entrypoint python 'faraday-compute:${SourceCommit}' \
  -I /run/runtime_check.py '${DatabaseHost}' '${AWS::Region}'
CHECK
chmod 700 /usr/local/sbin/faraday-check-runtime
install -d -m 755 /etc/systemd/system/faraday-compute.service.d
cat >/etc/systemd/system/faraday-compute.service.d/runtime.conf <<'UNIT'
[Service]
ExecStartPre=/usr/local/sbin/faraday-check-runtime
UNIT

#!/bin/bash
# CloudFormation substitutes only the named parameters/resources below.
set -euo pipefail
umask 077
export AWS_DEFAULT_REGION='${AWS::Region}'
export AWS_PAGER=''
dnf install -y docker
systemctl enable --now docker

# Match the separate EBS volume by its serial, never by NVMe enumeration order.
fc_serial=$(printf '%s' '${DataVolume}' | tr -d '-')
fc_device=''
for fc_attempt in $(seq 1 90); do
  fc_device=$(lsblk -dn -o PATH,SERIAL | awk -v wanted="$fc_serial" '$2 == wanted {print $1}')
  test -n "$fc_device" && break
  sleep 2
done
test -n "$fc_device"
fc_type=$(blkid -s TYPE -o value "$fc_device" || true)
if test -z "$fc_type"; then
  # Formatting is allowed only on the new volume with no existing signatures.
  test -z "$(wipefs --no-act --noheadings --output TYPE "$fc_device")"
  mkfs.ext4 -L faraday-data "$fc_device"
elif test "$fc_type" != ext4; then
  echo 'Unexpected data filesystem; refusing to format it' >&2
  exit 1
fi
mkdir -p /var/lib/faraday-compute/volume
fc_uuid=$(blkid -s UUID -o value "$fc_device")
printf 'UUID=%s /var/lib/faraday-compute/volume ext4 defaults,nofail 0 2\n' "$fc_uuid" >> /etc/fstab
mount /var/lib/faraday-compute/volume
mountpoint -q /var/lib/faraday-compute/volume
install -d -o 10000 -g 10000 -m 700 /var/lib/faraday-compute/volume/operator
install -d -o 10000 -g 10000 -m 700 /var/lib/faraday-compute/volume/backups
install -d -m 700 /etc/faraday-compute /opt/faraday-compute

# The launcher uploads the exact reviewed source archive after stack creation.
fc_downloaded=false
for fc_attempt in $(seq 1 180); do
  if aws s3 cp 's3://${Artifacts}/releases/${SourceCommit}.tar.gz' \
      /opt/faraday-compute/source.tar.gz --only-show-errors; then
    fc_downloaded=true
    break
  fi
  sleep 5
done
test "$fc_downloaded" = true
printf '%s  %s\n' '${SourceSha256}' /opt/faraday-compute/source.tar.gz | sha256sum --check
tar -xzf /opt/faraday-compute/source.tar.gz -C /opt/faraday-compute
docker build --file /opt/faraday-compute/source/deploy/operator.Dockerfile \
  --tag 'faraday-compute:${SourceCommit}' /opt/faraday-compute/source

# The secret never enters user-data, instance tags, source archives or process arguments.
aws secretsmanager get-secret-value --secret-id '${OperatorToken}' \
  --query SecretString --output text > /etc/faraday-compute/operator-token
chown 10000:10000 /etc/faraday-compute/operator-token
chmod 400 /etc/faraday-compute/operator-token
aws secretsmanager get-secret-value --secret-id '${DatabaseUrlSecret}' \
  --query SecretString --output text > /etc/faraday-compute/database-url
chown 10000:10000 /etc/faraday-compute/database-url
chmod 400 /etc/faraday-compute/database-url

install -d -m 755 /etc/faraday-compute/rds
# RDS_PREFLIGHT
cat > /etc/systemd/system/faraday-compute.service <<'UNIT'
[Unit]
Description=Faraday Compute operator
Requires=docker.service
After=docker.service network-online.target
RequiresMountsFor=/var/lib/faraday-compute/volume
[Service]
Restart=on-failure
RestartSec=10
TimeoutStopSec=90
ExecStartPre=/usr/bin/mountpoint -q /var/lib/faraday-compute/volume
ExecStartPre=-/usr/bin/docker rm -f faraday-compute
ExecStart=/usr/bin/docker run --rm --name faraday-compute --read-only --cap-drop ALL --security-opt no-new-privileges --memory 1g --cpus 1 --pids-limit 128 --tmpfs /tmp:rw,noexec,nosuid,size=64m,mode=1777 --log-opt max-size=10m --log-opt max-file=3 -p 127.0.0.1:8080:8080 -e FARADAY_TENANT=${Tenant} -e FARADAY_API_TOKEN_FILE=/run/operator-token -e FARADAY_DATABASE_URL_FILE=/run/database-url -e FARADAY_APPLY_ENABLED=false -e AWS_EC2_METADATA_DISABLED=true -v /etc/faraday-compute/operator-token:/run/operator-token:ro -v /etc/faraday-compute/database-url:/run/database-url:ro -v /etc/faraday-compute/rds:/etc/faraday/rds:ro -v /var/lib/faraday-compute/volume/operator:/data faraday-compute:${SourceCommit}
ExecStop=/usr/bin/docker stop --time 60 faraday-compute
[Install]
WantedBy=multi-user.target
UNIT

cat > /usr/local/sbin/faraday-backup <<'BACKUP'
#!/bin/bash
set -euo pipefail
umask 077
export AWS_DEFAULT_REGION='${AWS::Region}' AWS_PAGER=''
exec 9>/var/lock/faraday-backup.lock
flock -n 9
mountpoint -q /var/lib/faraday-compute/volume
fc_root=/var/lib/faraday-compute/volume/backups
fc_name=$(date -u +%Y%m%dT%H%M%SZ)
fc_needed=$(du -sb /var/lib/faraday-compute/volume/operator | cut -f1)
fc_available=$(df -PB1 "$fc_root" | awk 'NR == 2 {print $4}')
if test "$fc_available" -lt "$((fc_needed + 268435456))"; then
  echo 'Insufficient free space for a consistent local backup; operator remains running' >&2
  exit 1
fi
# Artifact files only: records are in Postgres, recovered by its own point-in-time restore.
# Restart even if snapshot creation or upload fails. No cloud retry releases budgets.
trap 'systemctl start faraday-compute' EXIT
systemctl stop faraday-compute
docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m,mode=1777 \
  -v /var/lib/faraday-compute/volume/operator:/data -v "$fc_root":/backups \
  'faraday-compute:${SourceCommit}' host backup "/backups/$fc_name"
systemctl start faraday-compute
tar -czf - -C "$fc_root" "$fc_name" | \
  aws s3 cp - "s3://${Artifacts}/backups/$fc_name.tar.gz" --sse AES256 --only-show-errors
# Remove only this script's successful local snapshot after the upload completes.
rm -rf -- "$fc_root/$fc_name"
BACKUP
chmod 700 /usr/local/sbin/faraday-backup

cat > /etc/systemd/system/faraday-backup.service <<'UNIT'
[Unit]
Description=Back up Faraday Compute to its private S3 prefix
RequiresMountsFor=/var/lib/faraday-compute/volume
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/faraday-backup
UNIT
cat > /etc/systemd/system/faraday-backup.timer <<'UNIT'
[Unit]
Description=Daily Faraday Compute backup
[Timer]
OnCalendar=*-*-* 03:00:00 UTC
Persistent=true
RandomizedDelaySec=5m
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now faraday-compute faraday-backup.timer

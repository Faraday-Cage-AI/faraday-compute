#!/usr/bin/env bash
# Run the packaged listener under its systemd restrictions on a private loopback.
# Usage (as root): bash rehearse.sh /absolute/path/to/studio-handoff EXPECTED_SHA256
set -euo pipefail
umask 077
[[ $EUID = 0 && $# = 2 && $1 = /* && $2 =~ ^[a-f0-9]{64}$ ]] || exit 2
here=$(cd "$(dirname "$0")" && pwd)
stage=$(mktemp -d /run/studio-rehearse-XXXXXXXX)
name=${stage##*/}
front=$name.service
runner=$name-check.service
cleanup() {
    # Only the two uniquely named transient services belong to this probe.
    systemctl stop "$runner" "$front" >/dev/null 2>&1 || :
    rm -rf -- "$stage"
}
trap cleanup EXIT
install -d -m 0755 "$stage/bin" "$stage/share/faraday-studio"
install -m 0755 "$1" "$stage/bin/studio-handoff"
printf '%s  %s\n' "$2" "$stage/bin/studio-handoff" | sha256sum --check --status
for file in admission inflight; do
    install -m 0644 /dev/null "$stage/share/faraday-studio/$file"
done
install -m 0644 "$here/handoff.sh" "$stage/share/faraday-studio"
install -m 0644 "$here/rehearse.py" "$stage"
chmod 0755 "$stage"

# Use the service's actual hardening and resource limits. A failed probe must
# exit rather than restart. Nothing is installed or enabled on the host.
options=()
binary=
while IFS= read -r line; do
    case "$line" in
        ExecStart=*) binary=${line#ExecStart=} ;;
        Type=exec|Restart=*|RestartSec=*|TimeoutStopSec=*) ;;
        *=*) options+=("--property=$line") ;;
    esac
done < <(sed -n '/^\[Service\]/,/^\[/p' "$here/faraday-studio-handoff.service")
[[ $binary = /usr/local/bin/studio-handoff ]]
[[ " ${options[*]} " == *" --property=DynamicUser=yes "* ]]
limits=(--quiet --collect --service-type=exec --property=RuntimeMaxSec=75
        --property=TimeoutStopSec=4 "--property=BindReadOnlyPaths=$stage:/usr/local")
systemd-run "${limits[@]}" --unit="$front" --property=PrivateNetwork=yes \
    "${options[@]}" "$stage/bin/studio-handoff"
pid=$(systemctl show --value -p MainPID "$front")
[[ $pid =~ ^[1-9][0-9]*$ ]]
net=$(readlink "/proc/$pid/ns/net")
[[ $net != "$(readlink /proc/1/ns/net)" && $net != "$(readlink /proc/self/ns/net)" ]]
[[ $(stat -c %u "/proc/$pid") != 0 ]]
locks=$stage/share/faraday-studio
systemd-run "${limits[@]}" --unit="$runner" --pipe --wait \
    --property="BindsTo=$front" --property="After=$front" \
    --property="NetworkNamespacePath=/proc/$pid/ns/net" \
    --property=ProtectSystem=strict --property=ProtectHome=yes \
    --property=NoNewPrivileges=yes --property=MemoryMax=96M \
    /usr/bin/python3 -I /usr/local/rehearse.py "$front" "$net" \
    "$(stat -c %d:%i "$locks/admission")" "$(stat -c %d:%i "$locks/inflight")"

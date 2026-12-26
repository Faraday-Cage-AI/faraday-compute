# Source this file as root in both the release and the backup runner. Keep
# their existing mutual exclusion locks. Descriptors 71 and 72 are reserved.
studio_drain() {
    local locks=/usr/local/share/faraday-studio
    [[ ! -L /proc/self/fd/71 && ! -L /proc/self/fd/72 ]] || return 1
    [[ -f $locks/admission && ! -L $locks/admission &&
       -f $locks/inflight && ! -L $locks/inflight &&
       ! $locks/admission -ef $locks/inflight ]] || return 1
    systemctl is-active --quiet faraday-studio-handoff.service || return 1
    exec 71<"$locks/admission" || return 1
    if ! flock -x -w 3 71; then
        exec 71<&-
        return 1
    fi
    # Hold new arrivals before waiting for existing responses. On timeout
    # keep the old operator serving, even if a stream lasts several minutes.
    if ! exec 72<"$locks/inflight" || ! flock -x -w 8 72; then
        exec 72<&- 71<&-
        return 1
    fi
}

studio_resume() {
    # The caller must also check the expected image and application readiness.
    # Keep admission closed for rollback if the private port is missing or
    # no longer denies anonymous access. Never probe the paused frontend.
    local status
    systemctl is-active --quiet faraday-studio-handoff.service || return 1
    status=$(curl --disable --noproxy '*' --silent --max-time 3 --output /dev/null \
        --write-out '%{http_code}' http://127.0.0.1:718/v1/session) || return 1
    [[ $status == 401 ]] || return 1
    # Unlock explicitly in case a child inherited either descriptor.
    flock -u 72 && flock -u 71 || return 1
    exec 72<&- 71<&-
}

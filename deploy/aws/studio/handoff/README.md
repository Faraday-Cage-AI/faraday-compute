# Keep the Studio origin open during single-host maintenance

The file-backed operator requires exclusive use of its volume. Keep the
connector and this loopback listener running independently of the operator.
During a planned replacement or backup the listener waits up to 25 seconds
for bodyless GET and HEAD requests. It sends a request upstream at most once.
A new submission while paused receives HTTP 503 with
`X-Faraday-Request-Accepted: false` and `Retry-After: 2`. A connection failure
after forwarding returns an ambiguous result. Look up the request before
submitting again. In-flight inference streams hold the drain open.

This is optional for Linux hosts using systemd. The operator image contains
`/usr/local/bin/studio-handoff` for extraction. Only the normal operator starts
inside that image. A normal image upgrade does not change host networking.

## Install once on the host

1. Check the approved image digest, verify both ports are private, and confirm
   the host reserves port 718 for privileged binds. Require a dedicated trusted
   host. Keep all existing workspace, storage and company authentication checks.
   No other service can own the backend port. Do not expose either port remotely.
2. Install the listener and the included service as root-owned files.
   Put `handoff.sh` in `/usr/local/share/faraday-studio`. In the same
   root-owned directory create two empty, root-owned files, `admission` and
   `inflight`, readable by the listener. Use a local filesystem supporting
   flock. Never replace either inode while running.
3. Schedule the one-time port change with no active work. Preserve the old
   units, image, launch scripts and their checksums for rollback. Leave the
   operator container listening on 8080. Publish it on **127.0.0.1:718**
   instead of 127.0.0.1:8080. The listener alone owns **127.0.0.1:8080**.
   Start the listener independently. Keep the connector pointed at its
   existing loopback address. Check direct readiness and verify an anonymous
   session request is denied on both ports before continuing.
4. Use the hooks below in every maintenance path. Check the new image and
   startup under the same operator lock. Rehearse rollback and reads across
   a stop before trusting the path. Removing the listener requires restoring
   the original port, verification scripts and units together.

## Maintenance contract

Source `handoff.sh` in the same Bash process that owns the release and backup
locks. Reserve file descriptors 71 and 72. Do not use a subshell. A separate
maintenance mutex must cover preparation, replacement and rollback.

- Finish preflight, image validation, schema compatibility and active job
  checks before calling `studio_drain`. Abort on failure **before** stopping
  the writer. Admission pauses first. Existing requests have eight seconds
  to finish. A busy stream cancels the maintenance attempt and keeps running.
- Recheck for active work over the direct, authenticated operator connection
  after draining. Stop only after this succeeds. Keep both locks while
  stopped, including while copying a consistent backup. Start the next
  operator and probe it directly. Calling the public listener for this probe
  would deadlock until the read times out.
- If startup fails, restore the previous verified operator while admission
  is still paused. Resume with `studio_resume` only after direct readiness
  and identity checks. The hook checks that the listener is active and
  the private session endpoint still returns 401. On failure it leaves the
  locks held by the caller. Handle the error and restore the old operator
  before exiting. Confirm the same version and anonymous denial through
  the listener. Upload completed backups after resuming. Exiting the
  maintenance process also releases its locks when its last inherited file
  descriptors close.
- The listener has a 128-request bound. A timeout or overflow returns 503.
  Measure client deadlines as well as HTTP status. An operator crash, host
  reboot or connector outage can still interrupt traffic.

## Verify

From `backend`, run `go test -race ./cmd/studio-handoff`. The Linux test also
executes the Bash hooks. The listener uses no database or model credentials.
It holds no response cache and writes no request logs.

### Rehearse before changing a host

On a trusted Linux systemd host, copy the binary from the approved image to a
temporary path. Compare against the expected binary digest from that image.
Run the following from this directory with a reviewed copy of the scripts.

```sh
sudo bash ./rehearse.sh /absolute/path/to/studio-handoff "$EXPECTED_SHA256"
```

The probe runs a temporary listener with the unit's service restrictions, a
private loopback, disposable locks and a synthetic HTTP origin. It verifies
the network namespace and lock identities before sending requests. It neither
installs a unit nor restarts the live operator. Allow about 30 seconds.

A passing run requires a busy request to cancel the stop, 20 reads to survive
a 16-second stop, refused submissions to stay out of the origin and a failed
anonymous-access check to hold a read until rollback. This does not verify
the live tunnel, database, release runner or nightly backup. Check those
separately through a scheduled replacement and restore.

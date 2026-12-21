"""Exercise the operator with a limited login, crash recovery and paired restores.

Uses disposable, uniquely named Docker volumes and a throwaway Postgres container
on a private network, containing synthetic data only. No AWS credentials, model
endpoint or Kubernetes context is passed to the image.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

POSTGRES = (
    "public.ecr.aws/docker/library/postgres:17-bookworm"
    "@sha256:d37cf83f425854e3332fe14def56d7f1562ee512fe7b7888b9754e3b62d32a85"
)


def docker(*args: str, ok: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=90)
    if ok and result.returncode:
        raise RuntimeError(f"Docker {args[0]} failed: {result.stderr or result.stdout}")
    return result


def start_database(prefix: str, postgres: str) -> str:
    """A disposable Postgres on its own network. Returns the database container name."""
    network, name = prefix + "-net", prefix + "-db"
    docker("network", "create", network)
    docker(
        "run",
        "-d",
        "--name",
        name,
        "--network",
        network,
        "--tmpfs=/var/lib/postgresql/data:rw,size=512m",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        postgres,
        "-c",
        "fsync=off",
    )
    for _ in range(60):
        ready = docker("exec", name, "pg_isready", "-U", "postgres", "-h", "127.0.0.1", ok=False)
        if ready.returncode == 0:
            return name
        time.sleep(1)
    raise RuntimeError("Postgres did not become ready: " + docker("logs", name).stdout)


def restore_database(name: str):
    """Restore into an empty database and make accidental reads of the original fail."""
    db = ("exec", name)
    docker(*db, "pg_dump", "-U", "postgres", "-Fc", "-f", "/tmp/studio.dump", "postgres")
    docker(*db, "createdb", "-U", "postgres", "-T", "template0", "restored")
    docker(
        *db,
        "psql",
        "-U",
        "postgres",
        "-d",
        "restored",
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        "ALTER DATABASE postgres ALLOW_CONNECTIONS false",
    )
    docker(
        *db,
        "pg_restore",
        "-U",
        "postgres",
        "--single-transaction",
        "--no-owner",
        "-d",
        "restored",
        "/tmp/studio.dump",
    )


def main(image: str, postgres: str = POSTGRES):
    prefix = "fc-host-check-" + secrets.token_hex(5)
    container = prefix + "-app"
    volumes = [prefix + "-data", prefix + "-backup", prefix + "-restore", prefix + "-nodb"]
    token = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory(prefix=prefix) as private:
        token_file = Path(private) / "token"
        token_file.write_text(token)
        # Parent is 0700. The synthetic secret must be readable by container uid 10000.
        token_file.chmod(0o444)
        options = [
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=64m,mode=1777",
            "--memory=1g",
            "--cpus=1",
            "--pids-limit=128",
            "-e",
            "FARADAY_TENANT=demo",
            "-e",
            "FARADAY_API_TOKEN_FILE=/run/operator-token",
            "-v",
            f"{token_file}:/run/operator-token:ro",
            "--network",
            prefix + "-net",
        ]
        for volume in volumes:
            docker("volume", "create", volume)

        def migrate_to(target):
            owner = f"FARADAY_DATABASE_URL=postgresql://postgres@{db}/{target}"
            docker(
                "run",
                "--rm",
                *options,
                "-e",
                owner,
                image,
                "db",
                "migrate",
                "--runtime-role",
                "studio_login",
            )
            return [*options, "-e", f"FARADAY_DATABASE_URL=postgresql://studio_login@{db}/{target}"]

        origin = ""

        def request(
            path: str,
            data=None,
            authenticated: bool = True,
            expected: int = 200,
            response_headers: dict | None = None,
        ):
            headers = {"Authorization": f"Bearer {token}"} if authenticated else {}
            if data is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(
                origin + path,
                headers=headers,
                data=json.dumps(data).encode() if data is not None else None,
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as response:
                    status, body, headers = response.status, response.read(), response.headers
            except urllib.error.HTTPError as exc:
                status, body, headers = exc.code, exc.read(), exc.headers
            if response_headers is not None:
                response_headers.update((key.lower(), value) for key, value in headers.items())
            assert status == expected, (path, status, body[:500])
            return json.loads(body) if body.startswith((b"{", b"[")) else body

        def start(volume: str):
            nonlocal origin
            docker(
                "run",
                "-d",
                "--name",
                container,
                *common,
                "-v",
                f"{volume}:/data",
                "-p",
                "127.0.0.1::8080",
                image,
            )
            port = json.loads(docker("inspect", container).stdout)[0]["NetworkSettings"]["Ports"][
                "8080/tcp"
            ][0]["HostPort"]
            origin = f"http://127.0.0.1:{port}"
            for _ in range(45):
                probe = docker(
                    "exec", container, "python", "-m", "faraday_compute.health_probe", ok=False
                )
                if probe.returncode == 0:
                    return
                time.sleep(1)
            raise RuntimeError("Operator did not become ready: " + docker("logs", container).stdout)

        try:
            db = start_database(prefix, postgres)
            docker(
                "exec",
                db,
                "psql",
                "-U",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "CREATE ROLE studio_login LOGIN",
            )
            common = migrate_to("postgres")
            missing = docker("run", "--rm", *common, image, ok=False)
            assert missing.returncode != 0 and "mounted persistent volume" in missing.stderr
            temporary = docker(
                "run",
                "--rm",
                *common,
                "--tmpfs=/data:rw,mode=0700,uid=10000,gid=10000",
                image,
                ok=False,
            )
            assert temporary.returncode != 0 and "local block filesystem" in temporary.stderr
            no_database = docker(
                "run",
                "--rm",
                *common,
                "-e",
                "FARADAY_DATABASE_URL=",
                "-v",
                f"{volumes[3]}:/data",
                image,
                ok=False,
            )
            assert no_database.returncode != 0
            assert "Set FARADAY_DATABASE_URL" in no_database.stderr, no_database.stderr
            start(volumes[0])
            timing = docker(
                "exec",
                container,
                "python",
                "-c",
                "import json,subprocess,time; samples=[]\n"
                "for _ in range(10):\n"
                " start=time.monotonic()\n"
                " r=subprocess.run(['python','-m','faraday_compute.health_probe'],"
                "capture_output=True,text=True,timeout=4)\n"
                " assert r.returncode==0 and r.stdout.strip()=='ready'\n"
                " samples.append(round(time.monotonic()-start,4))\n"
                "print(json.dumps(samples))",
            )
            probe_seconds = json.loads(timing.stdout)
            assert len(probe_seconds) == 10 and max(probe_seconds) < 4
            probe_config = json.loads(docker("inspect", container).stdout)[0]["Config"][
                "Healthcheck"
            ]
            assert probe_config["Test"] == [
                "CMD",
                "python",
                "-m",
                "faraday_compute.health_probe",
                "--live",
            ]
            assert probe_config["Timeout"] == 5_000_000_000
            bad_probe = docker(
                "exec",
                "-e",
                "FARADAY_API_TOKEN_FILE=/run/missing-test-token",
                container,
                "python",
                "-m",
                "faraday_compute.health_probe",
                ok=False,
            )
            assert bad_probe.returncode == 1 and bad_probe.stderr.strip() == "not ready"
            request("/v1/environments", authenticated=False, expected=401)
            request("/healthz", authenticated=False, expected=401)
            studio_headers: dict = {}
            studio_page = request("/studio/", authenticated=False, response_headers=studio_headers)
            assert b"Faraday" in studio_page
            script_src = next(
                directive
                for directive in studio_headers["content-security-policy"].split(";")
                if directive.strip().startswith("script-src")
            )
            assert "'sha256-" in script_src, script_src
            studio_asset = re.search(rb"_app/immutable/[^\"'\s?#)]+\.js", studio_page)
            assert studio_asset, "Studio page references no immutable script"
            asset_headers: dict = {}
            request(
                "/studio/" + studio_asset.group().decode(),
                authenticated=False,
                response_headers=asset_headers,
            )
            assert "max-age=31536000" in asset_headers["cache-control"], asset_headers
            assert "immutable" in asset_headers["cache-control"], asset_headers
            environment = request("/v1/environments/example", {}, expected=201)
            environments = request("/v1/environments")
            learning_draft = request(
                "/v1/training-drafts",
                {
                    "spec": {
                        "name": "host-check-learning",
                        "method": "sft_env",
                        "source": {"kind": "environments", "id": environment["id"]},
                    }
                },
                expected=201,
            )
            draft_route = f"/v1/training-drafts/{learning_draft['id']}"
            draft_events = request(draft_route + "/events")
            assert learning_draft["missing"] == ["Choose a base model and revision"]
            assert learning_draft["plan_id"] is None
            request(
                "/v1/inference/budgets",
                {
                    "name": "host-check",
                    "project": "synthetic",
                    "max_usd": "1",
                    "reserve_per_request_usd": "0.10",
                    "approval_ref": "synthetic-host-check",
                },
                expected=201,
            )
            budget = request("/v1/inference/budgets/host-check")
            duplicate = docker("run", "--rm", *common, "-v", f"{volumes[0]}:/data", image, ok=False)
            assert duplicate.returncode != 0 and "Another operator" in duplicate.stderr
            live_backup = docker(
                "exec", container, "faraday", "host", "backup", "/tmp/unsafe-backup", ok=False
            )
            assert live_backup.returncode != 0 and "Another operator" in live_backup.stderr
            docker("kill", "--signal=KILL", container)
            docker("rm", container)
            start(volumes[0])
            assert request("/v1/environments") == environments
            assert request("/v1/inference/budgets/host-check") == budget
            assert request(draft_route) == learning_draft
            assert request(draft_route + "/events") == draft_events
            environment_id = environment["id"]
            replay = request(f"/v1/environments/{environment_id}/verify", {})
            docker("stop", "--time=30", container)
            docker("rm", container)
            docker(
                "run",
                "--rm",
                *common,
                "-v",
                f"{volumes[0]}:/data",
                "-v",
                f"{volumes[1]}:/backups",
                image,
                "host",
                "backup",
                "/backups/snapshot",
            )
            restore_database(db)
            common = migrate_to("restored")
            docker(
                "run",
                "--rm",
                *common,
                "-v",
                f"{volumes[2]}:/data",
                "-v",
                f"{volumes[1]}:/backups:ro",
                image,
                "host",
                "restore",
                "/backups/snapshot",
            )
            start(volumes[2])
            assert request("/v1/environments") == environments
            assert request("/v1/inference/budgets/host-check") == budget
            assert request(draft_route) == learning_draft
            assert request(draft_route + "/events") == draft_events
            assert request(f"/v1/environments/{environment_id}/verify", {}) == replay
            print(
                json.dumps(
                    {
                        "status": "passed",
                        "image": image,
                        "unauthorized_status": 401,
                        "studio_csp_hash_and_immutable_asset": True,
                        "ephemeral_storage_rejected": True,
                        "missing_database_rejected": True,
                        "concurrent_operator_rejected": True,
                        "live_backup_rejected": True,
                        "crash_recovery": True,
                        "fresh_database_restore": True,
                        "restricted_runtime_login": True,
                        "fresh_volume_artifact_restore": True,
                        "learning_draft_and_audit_restored": True,
                        "synthetic_environment_id": environment_id,
                        "paid_model_calls": 0,
                        "probe_seconds": probe_seconds,
                        "probe_deadline_seconds": 5,
                        "missing_probe_credential_rejected": True,
                    },
                    indent=2,
                )
            )
        finally:
            docker("rm", "--force", container, prefix + "-db", ok=False)
            docker("network", "rm", prefix + "-net", ok=False)
            for volume in volumes:
                docker("volume", "rm", volume, ok=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("--postgres", default=POSTGRES)
    args = parser.parse_args()
    main(args.image, args.postgres)

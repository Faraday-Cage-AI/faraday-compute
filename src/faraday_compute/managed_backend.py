"""Durable execution adapters. Local execution is synthetic CPU qualification only."""

import base64
import copy
import fcntl
import json
import os
import socket
import subprocess
import sys
import time

from .compute_policy import require_local_compute
from .managed_files import read_file, write_once
from .managed_kube import ManagedKubernetes
from .source_data import encode
from .store import Conflict


class LocalQualification:
    def __init__(self, runs):
        self.runs = runs
        self.children = []

    def preflight(self):
        # No automatic download, provider calls, GPU, or customer data fallback.
        if self.runs.profile.compute.backend != "local-qualification":
            raise Conflict("Local qualification must be explicitly configured")

    def candidate_url(self, run):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        return f"http://127.0.0.1:{port}/v1"

    def contracts(self, run, role, deadline, token):
        return [
            {
                "kind": "Process",
                "name": role,
                "run_id": run["id"],
                "deadline": deadline,
                "base_url": run["result"].get("candidate_url") if role == "candidate" else None,
            }
        ]

    def observe(self, identifier, role, receipt):
        folder = self.runs.files.folder(identifier)
        status = folder / f"{role}.status.json"

        def recorded():
            if not status.exists():
                return None
            result = json.loads(read_file(status))
            if result["role"] != role or result["deadline"] != receipt["deadline"]:
                raise Conflict("Local worker receipt changed")
            return result

        if (result := recorded()) is not None:
            return result
        lock = os.open(folder / f"{role}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"phase": "running"}
            # The supervisor may publish its receipt and release the lock after
            # our first read. Recheck while holding it before declaring unknown.
            return recorded() or {
                "phase": "unknown" if (folder / f"{role}.started").exists() else "absent"
            }
        finally:
            os.close(lock)

    def ensure(self, contract, *, allow_create, uid=None):
        identifier, role = contract["run_id"], contract["name"]
        state = self.observe(identifier, role, contract)
        if state["phase"] != "absent":
            if state["phase"] == "unknown":
                raise Conflict("Local worker ended without a verified receipt")
            return contract
        if not allow_create:
            raise Conflict("Local launch outcome is unknown; do not repeat training")
        folder = self.runs.files.folder(identifier)
        args = [
            sys.executable,
            "-m",
            "faraday_compute.managed_process",
            "--folder",
            str(folder),
            "--role",
            role,
            "--deadline",
            str(contract["deadline"]),
        ]
        if role == "candidate":
            from urllib.parse import urlsplit

            args += [
                "--port",
                str(urlsplit(contract["base_url"]).port),
                "--token-file",
                str(self.runs.controller.token_path(identifier)),
            ]
        # The supervisor strips host credentials before starting the fixed worker.
        require_local_compute()
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.children = [p for p in self.children if p.poll() is None] + [process]
        expires = time.monotonic() + 3
        while time.monotonic() < expires:
            if self.observe(identifier, role, contract)["phase"] != "absent":
                return contract
            if process.poll() is not None:
                break
            time.sleep(0.02)
        raise Conflict("Local launch was not confirmed; inspect its recorded operation")

    def remove(self, identifier, role, receipt):
        folder = self.runs.files.folder(identifier)
        write_once(folder / f"{role}.stop", b"stop\n")
        state = self.observe(identifier, role, receipt)
        # Unknown means the supervisor may have died before reaping its child.
        # Keep the run in attention and its cost hold; never signal a recycled PID.
        if state["phase"] == "unknown":
            raise Conflict("Local worker termination could not be confirmed")
        return state["phase"] != "running"


class KubernetesBackend(ManagedKubernetes):
    def __init__(self, runs, driver=None):
        super().__init__(runs.settings, runs.profile, driver)
        self.runs = runs

    def candidate_url(self, run):
        return f"http://fc-{run['id']}-candidate.{self.compute.namespace}.svc.cluster.local:8000/v1"

    def contracts(self, run, role, deadline, token):
        folder = self.runs.files.folder(run["id"])
        if "serving_from" in run:
            binding = run["result"]["checkpoint_binding"]
        else:
            binding = run["result"]["training_input"]["binding"]
        config = {"binding.json": binding}
        config["training.json" if role == "training" else "limits.json"] = json.loads(
            read_file(
                folder / "control" / ("training.json" if role == "training" else "limits.json")
            )
        )
        # These documents are persisted as operation contracts once. Reconciliation
        # uses the stored bytes, never a newly calculated deadline or resource spec.
        lifetime = max(1, int(deadline - time.time()))
        documents = self.resources(run, role, config, lifetime, token=token)
        for document in documents:
            if document["kind"] == "Secret":
                document.pop("data")  # Credential stays in the private host token file.
        return documents

    def ensure(self, resource, *, allow_create, uid=None):
        resource = copy.deepcopy(resource)
        if resource["kind"] == "Secret":
            token = read_file(
                self.runs.controller.token_path(
                    resource["metadata"]["labels"]["faraday.compute/managed-run"]
                ),
                4096,
            )
            resource["data"] = {"token": base64.b64encode(token).decode()}
            from .managed_kube import CONTRACT
            from .source_data import sha

            annotation = resource["metadata"].pop("annotations")
            if sha(encode(resource)) != annotation[CONTRACT]:
                raise Conflict("Candidate credential no longer matches its operation")
            resource["metadata"]["annotations"] = annotation
        if allow_create:
            require_local_compute()
        return super().ensure(resource, allow_create=allow_create, uid=uid)

    def discover(self, contract, identifier, role):
        current = self._resource(contract["kind"], contract["metadata"]["name"])
        if not current:
            return None
        from .managed_kube import CONTRACT

        self._owned(current, identifier, role, contract["metadata"]["annotations"][CONTRACT])
        return {
            "kind": contract["kind"],
            "name": contract["metadata"]["name"],
            "uid": current["metadata"]["uid"],
        }

"""Activate an operator-approved Studio session, then submit one synthetic order.

Run from a trusted backend with Python 3.11+ and httpx. Supply the following
through a secret manager or process environment. Do not embed them in a web app.

STUDIO_ACCESS_TOKEN      company access token for the protected Studio host
FARADAY_APPLICATION_KEY  workspace application credential
FARADAY_WORKSPACE        workspace identifier
FARADAY_MODEL            endpoint name
FARADAY_CHECKPOINT       approved SHA-256 of the trained adapter

This is a real API client. POST can start a funded GPU and consume an inference
hold. It cannot create a lease. Never retry an unknown inference outcome.
"""

import os
import re
import time
from uuid import uuid4

import httpx


def setting(name, pattern):
    value = os.environ.get(name, "")
    if not re.fullmatch(pattern, value):
        raise SystemExit(f"Check {name} before connecting.")
    return value


def run():
    origin = "https://studio.faradaycompute.com"
    space = setting("FARADAY_WORKSPACE", r"ws-[0-9a-f]{16}")
    endpoint = setting("FARADAY_MODEL", r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}")
    checkpoint = setting("FARADAY_CHECKPOINT", r"[a-f0-9]{64}")
    access = setting("STUDIO_ACCESS_TOKEN", r"[!-~]{32,4096}")
    key = setting("FARADAY_APPLICATION_KEY", r"fci_[0-9a-f]{32}\.[A-Za-z0-9_-]{43}")
    headers = {
        "Authorization": "Bearer " + access,
        "X-Faraday-Application-Key": key,
        "Origin": origin,
        "X-Faraday-CSRF": "1",
    }
    base = f"{origin}/w/{space}/v1"
    path = f"{base}/models/{endpoint}"
    with httpx.Client(headers=headers, timeout=35, follow_redirects=False, trust_env=False) as api:
        response = api.post(f"{path}/activate", json={"checkpoint_sha256": checkpoint})
        deadline = time.monotonic() + 840
        while True:
            if response.status_code == 409:
                raise SystemExit("Check the approved revision and the operator's launch window.")
            if response.status_code not in (200, 202):
                raise SystemExit(f"Activation stopped with HTTP {response.status_code}.")
            status = response.json()
            if status.get("checkpoint_sha256") != checkpoint or status.get("model") != endpoint:
                raise SystemExit("Studio returned a different binding. No order submitted.")
            if time.monotonic() > deadline or time.time() + 35 >= status["expires_at"]:
                raise SystemExit("Insufficient remaining session time. No order submitted.")
            if status["state"] == "ready":
                break
            if status["state"] != "starting":
                raise SystemExit("The worker has not been activated. No order submitted.")
            time.sleep(3)
            response = api.get(f"{path}/activation")

        request_id = str(uuid4())
        print("Receipt ID", request_id, flush=True)
        try:
            result = api.post(
                f"{base}/chat/completions",
                headers={
                    "Idempotency-Key": request_id,
                    "X-Faraday-Queue-Seconds": "10",
                    "X-Faraday-Batch-Window-Ms": "25",
                },
                json={
                    "model": endpoint,
                    "max_tokens": 4,
                    "stream": False,
                    "messages": [
                        {"role": "user", "content": "Order 1200 | QA B | Stock 1550 | Reserved 350"}
                    ],
                },
            )
        except httpx.HTTPError:
            raise SystemExit(
                f"Unknown outcome. Check {base}/inference/requests/{request_id}."
            ) from None
        if result.status_code == 409 and result.json().get("code") == "order_review":
            raise SystemExit("Order withheld. Review it before release.")
        if result.status_code != 200:
            raise SystemExit(f"HTTP {result.status_code}. Check the receipt before retrying.")
        answer = result.json()["choices"][0]["message"]["content"]
        if answer not in ("ship", "hold"):
            raise SystemExit("Unexpected reply. Send to manual review.")
        print("Synthetic order decision", answer)


if __name__ == "__main__":
    run()

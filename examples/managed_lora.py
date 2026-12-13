"""Run with uv run examples/managed_lora.py --help. Use a trusted operator shell."""

import argparse
import json
import os
from pathlib import Path
from uuid import UUID

import httpx

RUNS = "/v1/managed-runs"


def connection():
    url = httpx.URL(os.environ.get("FARADAY_WORKSPACE", ""))
    if (
        url.scheme != "https"
        or not url.host
        or url.userinfo
        or url.raw_path != b"/"
        or url.fragment
    ):
        raise ValueError("Set FARADAY_WORKSPACE to the trusted HTTPS workspace origin")
    token = os.environ.get("FARADAY_API_TOKEN")
    if not token:
        raise ValueError("Set FARADAY_API_TOKEN in the operator environment")
    headers = {"Authorization": f"Bearer {token}"}
    client_id = os.environ.get("CF_ACCESS_CLIENT_ID")
    secret = os.environ.get("CF_ACCESS_CLIENT_SECRET")
    if bool(client_id) != bool(secret):
        raise ValueError("Provide both company access headers or neither")
    if client_id:
        headers.update({"CF-Access-Client-Id": client_id, "CF-Access-Client-Secret": secret})
    return httpx.Client(
        base_url=url, headers=headers, timeout=60, trust_env=False, follow_redirects=False
    )


def checked(response):
    response.raise_for_status()
    return response.json()


def execute(client, args):
    if args.action == "catalog":
        return checked(client.get(RUNS + "/catalog"))
    if args.action == "preview":
        options = {
            "name": args.name,
            "dataset": args.dataset,
            "method": args.method,
            "lora_rank": args.rank,
            "max_steps": args.steps,
            "batch_size": args.batch_size,
            "gradient_accumulation_steps": args.gradient_accumulation_steps,
            "metric": args.metric,
            "serving_requests": args.requests,
        }
        for key in ("feedback_origin", "feedback_ref", "reward_model"):
            if value := getattr(args, key, None):
                options[key] = value
        if args.model:
            options["model"] = args.model
        preview = checked(client.post(RUNS + "/prepare", json=options))
        if preview["reserved"] is not False or preview["adapter"] != "lora":
            raise ValueError("Unexpected preview response")
        plan = {"workspace": str(client.base_url), "preview": preview}
        fd = os.open(args.plan, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(plan, stream, indent=2)
        return preview

    plan = json.loads(args.plan.read_bytes())
    if plan["workspace"] != str(client.base_url):
        raise ValueError("This plan belongs to another workspace")
    body = plan["preview"]["request"]
    path = RUNS + "/" + UUID(body["id"]).hex
    if args.action == "submit":
        # Send the saved UUID and limits unchanged, including after a lost response.
        return checked(client.post(RUNS, json=body))
    if args.action == "stop":
        return checked(client.post(path + "/stop"))
    return checked(client.get(path + ("/metrics" if args.action == "metrics" else "")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("catalog", help="List permitted models, methods and allowances")
    preview = actions.add_parser("preview", help="Check a dataset and save a new plan for review")
    preview.add_argument("plan", type=Path)
    preview.add_argument("dataset", help="Prepared dataset ID")
    preview.add_argument("--name", default="lora-run")
    preview.add_argument("--method", choices=["sft", "dpo", "reward", "grpo"], required=True)
    preview.add_argument("--model")
    preview.add_argument("--feedback-origin", choices=["human", "synthetic"])
    preview.add_argument("--feedback-ref", help="Review record reference for reward training")
    preview.add_argument("--reward-model", help="Reward name from catalog for GRPO")
    preview.add_argument("--rank", type=int, default=16)
    preview.add_argument("--steps", type=int, default=64)
    preview.add_argument("--batch-size", type=int, default=1)
    preview.add_argument("--gradient-accumulation-steps", type=int, default=2)
    preview.add_argument("--requests", type=int, default=5, help="Maximum serving requests")
    preview.add_argument("--metric", choices=["exact_match", "json_match"], default="exact_match")
    for action, help_text in (
        ("submit", "Start billable work using the reviewed plan"),
        ("status", "Read the run and evaluation"),
        ("metrics", "Read training metrics"),
        ("stop", "Request shutdown"),
    ):
        actions.add_parser(action, help=help_text).add_argument("plan", type=Path)
    args = parser.parse_args()
    try:
        with connection() as client:
            print(json.dumps(execute(client, args), indent=2))
    except httpx.HTTPStatusError as exc:
        raise SystemExit(
            f"Workspace returned HTTP {exc.response.status_code}. Check Studio."
        ) from None
    except httpx.RequestError:
        raise SystemExit(
            "Request interrupted. Use status with the same plan before retrying."
        ) from None
    except FileExistsError:
        raise SystemExit("Plan already exists. Keep it for status and safe retries.") from None
    except (OSError, KeyError, ValueError, TypeError, httpx.InvalidURL):
        raise SystemExit("Check the HTTPS workspace, credentials, plan and API response.") from None


if __name__ == "__main__":
    main()

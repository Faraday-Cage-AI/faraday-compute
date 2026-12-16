"""Interactive stdio example. Preview by default, one model and approval at a time."""

import argparse
import asyncio
import json
import os
import re
import sys
import time
from uuid import uuid4

from mcp import Client, StdioServerParameters

RECIPE = {
    "task": "compare",
    "left": "OnHand",
    "right": "Needed",
    "yes": "ship",
    "no": "hold",
    "count": 200,
    "seed": 66194,
    "edge_percent": 50,
}


def show(value):
    # Keep all control characters in operator-supplied fields escaped on the terminal.
    print(json.dumps(value, indent=2), flush=True)


class TargetClient:
    def __init__(self, client, target):
        self.client = client
        self.target = target

    async def call_tool(self, name, args, **options):
        return await self.client.call_tool(name, {**args, "compute_target": self.target}, **options)


async def rpc(client, name, /, **args):
    reply = await client.call_tool(
        name,
        args,
        read_timeout_seconds=1900 if name in {"transfer_checkpoint", "checkpoint_status"} else 180,
    )
    if reply.is_error:
        show(reply.content[0].text)
        raise RuntimeError(f"{name} failed. Check the original ID in Studio before retrying.")
    return reply.structured_content


def verify(row):
    numbers = dict(re.findall(r"\b(OnHand|Needed)[ =:]+(\d+)\b", row["prompt"]))
    expected = "ship" if int(numbers["OnHand"]) >= int(numbers["Needed"]) else "hold"
    if row["answer"] != expected:
        raise ValueError("Generator and inventory check disagree")


async def prepare(client, reviewer):
    preview = await rpc(client, "preview_synthetic", **RECIPE)
    page = preview
    groups = set()
    while True:
        for row in page["rows"]:
            verify(row)
            if row["group"] in groups:
                raise ValueError("Unexpected group overlap")
            groups.add(row["group"])
        if reviewer or page is preview:
            show(page["rows"])
        if page["next_offset"] is None:
            break
        page = await rpc(
            client,
            "review_data",
            preview_id=preview["preview_id"],
            offset=page["next_offset"],
            limit=20,
        )
    if len(groups) != RECIPE["count"]:
        raise ValueError("Incomplete preview")
    print(f"Checked {len(groups)} synthetic inventory decisions.")
    if not reviewer:
        return None
    catalog = await rpc(client, "training_catalog")
    show(
        {
            "workspace": preview["workspace_id"],
            "compute_target": preview["compute_target"],
            "project": catalog.get("project"),
            "reviewer": reviewer,
        }
    )
    if (
        input(
            "Approve all rows for training, evaluation and a retained evaluation copy? Type SAVE: "
        )
        != "SAVE"
    ):
        return None
    saved = await rpc(
        client,
        "save_data",
        preview_id=preview["preview_id"],
        name=f"inventory-{uuid4().hex[:8]}",
        project=catalog.get("project") or "workspace",
        approved_by=reviewer,
        principals=[reviewer],
        rights_ref="Synthetic inventory example, seed 66194",
        approved_for_training_and_evaluation=True,
        approve_retained_copy=True,
    )
    show(saved)
    return saved


async def launch(client, action, quote):
    show(quote)
    if not quote.get("run_id"):
        return None
    amount = quote["total_hold_usd"]
    print("Review the destination and request above. A hold is not an invoice cap.")
    if input(f"Type the exact USD hold {amount} to approve {action}, or Enter to skip: ") != amount:
        return None
    result = await rpc(
        client,
        action,
        run_id=quote["run_id"],
        approval_digest=quote["approval_digest"],
        max_hold_usd=amount,
        approved=True,
    )
    show(result)
    return result


async def follow(client, name, run_id, done):
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        state = await rpc(client, name, run_id=run_id)
        if done(state):
            show(state)
            return state
        show({"run_id": run_id, "state": state.get("phase", state.get("status"))})
        await asyncio.sleep(5)
    raise TimeoutError(f"Polling stopped. Job may still be active. Check {name} for {run_id}.")


async def handoff(client, run_id, destination):
    route = {"run_id": run_id, "destination": destination}
    preview = await rpc(client, "quote_checkpoint_transfer", **route)
    show(preview)
    if input("Type COPY to transfer the two files, or press Enter to skip. ") != "COPY":
        return
    receipt = await rpc(
        client,
        "transfer_checkpoint",
        preview_id=preview["preview_id"],
        approval_digest=preview["approval_digest"],
        approved=True,
    )
    show(receipt)
    status = await rpc(client, "checkpoint_status", **route)
    if status["state"] != "verified" or any(
        result["checkpoint_sha256"] != preview["checkpoint_sha256"] for result in (receipt, status)
    ):
        raise RuntimeError("Destination verification failed. Keep the checkpoint inactive.")
    show(status)


async def train(client, saved, model, args):
    dataset = saved["dataset"]["id"]
    env = saved["evaluation"]["environment_id"]
    quote = await rpc(
        client,
        "quote_training",
        name=f"inventory-{uuid4().hex[:8]}",
        dataset=dataset,
        model=model,
        method="sft",
        lora_rank=8,
        max_steps=90,
        batch_size=2,
        serving_requests=12,
        instance_type=args.instance,
    )
    started = await launch(client, "start_training", quote)
    if not started:
        return
    rid = started["id"]
    finished = {"serving", "artifact_ready", "evaluation_failed", "stopped", "failed", "attention"}
    state = await follow(client, "training_status", rid, lambda row: row["phase"] in finished)
    if state["phase"] != "serving":
        if args.checkpoint_destination and state["phase"] in {"artifact_ready", "stopped"}:
            await handoff(client, rid, args.checkpoint_destination)
        return
    try:
        endpoint = state["endpoint"]["model"]
        plan = await rpc(
            client,
            "plan_benchmark",
            environment_id=env,
            models=[endpoint, *args.reference],
            split="dev",
            protocol="direct_answer",
            max_cases=10,
            max_requests=10 * (1 + len(args.reference)),
        )
        run = await launch(client, "start_benchmark", plan)
        if run:
            await follow(client, "benchmark_status", run["id"], lambda row: not row["active"])
            if args.reference:
                show(
                    await rpc(
                        client,
                        "task_economics",
                        run_id=run["id"],
                        deadline_ms=2000,
                        baseline=args.reference[0],
                    )
                )
        query = await rpc(
            client,
            "quote_inference",
            model=endpoint,
            max_tokens=4,
            prompts=[
                "Return ship when OnHand is at least Needed, otherwise hold. "
                "Label only.\nOnHand 9 | Needed 10"
            ],
        )
        await launch(client, "start_inference", query)
    finally:
        show({"serving_run": rid, "workspace": state["workspace_id"]})
        if (
            input("Type STOP to release this session now, or Enter to keep its existing lease: ")
            == "STOP"
        ):
            await rpc(
                client,
                "stop_training",
                run_id=rid,
                confirm_workspace=state["workspace_id"],
                approved=True,
            )
            await follow(
                client, "training_status", rid, lambda row: row["phase"] in finished - {"serving"}
            )

    if args.checkpoint_destination:
        await handoff(client, rid, args.checkpoint_destination)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compute-target", help="Host-approved target name")
    parser.add_argument("--list-targets", action="store_true", help="Discover compute and exit")
    parser.add_argument("--reviewer", help="Show all rows and ask before saving as this reviewer")
    parser.add_argument(
        "--model", action="append", default=[], help="Repeat for a second catalog model"
    )
    parser.add_argument("--instance", default="auto")
    parser.add_argument(
        "--reference", action="append", default=[], help="Registered reference endpoint"
    )
    parser.add_argument("--checkpoint-destination", help="Review the LoRA transfer after a run")
    parser.add_argument(
        "--transfer-run", help="Use an existing training run without starting a job"
    )
    args = parser.parse_args()
    if args.transfer_run and (args.model or args.reviewer or not args.checkpoint_destination):
        parser.error("Use --transfer-run with --checkpoint-destination and no training options")
    if args.checkpoint_destination and not (args.transfer_run or args.model):
        parser.error("Select a --transfer-run or --model for the checkpoint")
    if args.model and not args.reviewer:
        parser.error("A reviewer is required to save a training dataset")
    if len(args.reference) > 3 or len(set(args.reference)) != len(args.reference):
        parser.error("Use up to three different reference endpoints")
    env = {
        k: os.environ[k]
        for k in (
            "FARADAY_WORKSPACE",
            "FARADAY_URL",
            "FARADAY_API_TOKEN_FILE",
            "FARADAY_API_TOKEN",
            "FARADAY_MCP_MAX_HOLD_USD",
            "FARADAY_MCP_TARGETS_FILE",
        )
        if k in os.environ
    }
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "faraday_compute.mcp"], env=env
    )
    async with Client(server) as connection:
        targets = await rpc(connection, "list_compute_targets")
        show(targets)
        if args.list_targets:
            return
        if targets["selection_required"] and not args.compute_target:
            parser.error("Select one of the listed targets with --compute-target")
        target = args.compute_target or "default"
        if target not in {t["compute_target"] for t in targets["targets"] if t["connected"]}:
            parser.error("Choose a connected target from --list-targets")
        client = TargetClient(connection, target)
        if args.checkpoint_destination:
            entry = next(t for t in targets["targets"] if t["compute_target"] == target)
            if args.checkpoint_destination not in {
                s["name"] for s in entry["checkpoint_destinations"]
            }:
                parser.error("Choose a checkpoint destination listed for this target")
        if args.transfer_run:
            await handoff(client, args.transfer_run, args.checkpoint_destination)
            return
        show(await rpc(client, "capabilities"))
        show(await rpc(client, "training_catalog"))
        saved = await prepare(client, args.reviewer)
        if saved:
            show(await rpc(client, "check_dataset", dataset_id=saved["dataset"]["id"]))
            for model in args.model:
                await train(client, saved, model, args)


if __name__ == "__main__":
    asyncio.run(main())

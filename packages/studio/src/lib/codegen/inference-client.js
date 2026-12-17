// @ts-check

/**
 * Copyable inference client examples. Every value is plain text.
 *
 * @typedef {object} InferenceClientExamples
 * @property {string} check cURL command that checks the scoped credential without a model call.
 * @property {string} body Request JSON for the cURL send step (`request.json`).
 * @property {string} call cURL command that sends `request.json` with an idempotency key.
 * @property {string} status cURL command that reads the receipt of a prior attempt.
 * @property {string} python Complete Python program (`faraday_inference.py`).
 */

// Per Datta, Compute build chat, 10 December 2026: make the developer handoff
// direct, preserve the selected model and keep cost/data permissions explicit.
/**
 * Builds the Python and cURL examples for one registered model.
 *
 * @param {string} origin Origin that serves the inference API, normally the Studio page's `location.origin`.
 * @param {string} model Registered model or alias name.
 * @param {boolean} [access] Include Cloudflare Access service headers (HTTPS only).
 * @param {number} [outputLimit] Endpoint output token ceiling; capped at 128.
 * @returns {InferenceClientExamples}
 * @throws {Error} When the model name, origin or access combination is not allowed.
 */
export function inferenceClientExamples(
    origin,
    model,
    access = false,
    outputLimit = 128,
) {
    if (!/^[a-z][a-z0-9-]{0,62}$/.test(model))
        throw new Error("Choose a registered model name.");
    const target = new URL(origin);
    const local =
        target.protocol === "http:" &&
        ["localhost", "127.0.0.1", "[::1]"].includes(target.hostname);
    if (target.protocol !== "https:" && !local)
        throw new Error("Use an HTTPS instance, or loopback for a local test.");
    if (access && local)
        throw new Error("Company access headers require HTTPS.");
    const limit = Math.min(
        128,
        Number.isInteger(outputLimit) && outputLimit > 0 ? outputLimit : 128,
    );
    const common =
        `  -H "Authorization: Bearer \${FARADAY_INFERENCE_TOKEN:?Set the application credential}"` +
        (access
            ? ` \\\n  -H "CF-Access-Client-Id: \${CF_ACCESS_CLIENT_ID:?Set the approved service ID}" \\\n  -H "CF-Access-Client-Secret: \${CF_ACCESS_CLIENT_SECRET:?Set the approved service secret}"`
            : "");
    const curl = `curl --disable --proto '${local ? "=http" : "=https"}' --fail-with-body --noproxy '*' --retry 0`;
    const payload = JSON.stringify(
        {
            model,
            messages: [
                {
                    role: "user",
                    content: "Replace with your approved request.",
                },
            ],
            max_tokens: limit,
        },
        null,
        2,
    );
    const headers = access
        ? '\n        "CF-Access-Client-Id": os.environ["CF_ACCESS_CLIENT_ID"],\n        "CF-Access-Client-Secret": os.environ["CF_ACCESS_CLIENT_SECRET"],'
        : "";
    // SDK options verified with the pinned openai 3.66.0 runtime. The executable
    // example defaults to GET-only checks; --send and a retained UUID are required.
    const python = `# Install: python -m pip install 'openai==3.66.0'
# Check access: python faraday_inference.py
# Send: python faraday_inference.py --send --prompt-file prompt.txt
# Check a prior attempt: python faraday_inference.py --status
# For send/status, set REQUEST_ID to the same retained UUID.
import argparse
import json
import os
from pathlib import Path
from uuid import UUID
from openai import APIError, OpenAI, DefaultHttpx2Client

parser = argparse.ArgumentParser()
action = parser.add_mutually_exclusive_group()
action.add_argument("--send", action="store_true")
action.add_argument("--status", action="store_true")
parser.add_argument("--prompt-file")
args = parser.parse_args()
model = ${JSON.stringify(model)}
request_id = None
if args.send or args.status:
    request_id = str(UUID(os.environ["REQUEST_ID"]))
    print("Request ID:", request_id, flush=True)
if args.send and not args.prompt_file:
    parser.error("--send requires --prompt-file with approved input")

with OpenAI(
    base_url=${JSON.stringify(origin + "/v1")},
    api_key=os.environ["FARADAY_INFERENCE_TOKEN"],
    max_retries=0,
    timeout=145.0,
    default_headers={${headers}
    },
    http_client=DefaultHttpx2Client(trust_env=False, follow_redirects=False),
) as client:
    try:
        if args.status:
            record = client.get("/inference/requests/" + request_id, cast_to=dict)
            if not isinstance(record, dict) or record.get("id") != request_id:
                raise SystemExit("Expected a Faraday request receipt; check the API route.")
            print(json.dumps(record, indent=2))
        else:
            access = client.with_options(timeout=15.0).get("/inference/credentials/self", cast_to=dict)
            if not isinstance(access, dict) or access.get("kind") != "faraday_inference_access":
                raise SystemExit("Expected scoped Faraday access; check the API route.")
            if model not in {item.id for item in client.models.list()}:
                raise SystemExit("This credential cannot currently use " + model)
            if not args.send:
                print("Access checked for", model, "(no model request sent)")
            else:
                prompt = Path(args.prompt_file).read_text(encoding="utf-8")
                if not prompt.strip() or len(prompt) > access["max_input_chars"]:
                    raise SystemExit("Input is empty or exceeds this credential's limit.")
                response = client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": prompt}],
                    max_tokens=min(${limit}, access["max_output_tokens"]),
                    stream=False,
                    extra_headers={"Idempotency-Key": request_id, "X-Faraday-Queue-Seconds": "15", "X-Faraday-Batch-Window-Ms": "auto"},
                )
                print(response.choices[0].message.content)
    except APIError as error:
        next_step = ("Check the same REQUEST_ID with --status before another attempt."
                     if args.send or args.status else "Check your credential and API route. No model request sent.")
        raise SystemExit("Request failed (HTTP " + str(getattr(error, "status_code", "unknown"))
                         + "). " + next_step)
`;
    return {
        check: `${curl} --max-time 15 \\\n  '${origin}/v1/inference/credentials/self' \\\n${common}`,
        body: payload,
        call: `# Save approved input as request.json. Set and retain REQUEST_ID before sending.\n${curl} --max-time 145 \\\n  '${origin}/v1/chat/completions' \\\n${common} \\\n  -H "Content-Type: application/json" \\\n  -H "X-Faraday-Queue-Seconds: 15" \\\n  -H "X-Faraday-Batch-Window-Ms: auto" \\\n  -H "Idempotency-Key: \${REQUEST_ID:?Set a fresh UUID}" \\\n  --data-binary @request.json`,
        status: `${curl} --max-time 15 \\\n  "${origin}/v1/inference/requests/\${REQUEST_ID:?Use the original request UUID}" \\\n${common}`,
        python,
    };
}

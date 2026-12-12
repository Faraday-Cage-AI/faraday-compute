"use strict";

// Per Datta, Compute build chat, 10 December 2026: make the developer handoff
// direct, preserve the selected model and keep cost/data permissions explicit.
function inferenceClientExamples(model, access = false, outputLimit = 128) {
  if (!/^[a-z][a-z0-9-]{0,62}$/.test(model)) throw Error("Choose a registered model name.");
  const origin = location.origin, target = new URL(origin);
  const local = target.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(target.hostname);
  if (target.protocol !== "https:" && !local) throw Error("Use an HTTPS instance, or loopback for a local test.");
  if (access && local) throw Error("Company access headers require HTTPS.");
  const limit = Math.min(128, Number.isInteger(outputLimit) && outputLimit > 0 ? outputLimit : 128);
  const common = `  -H "Authorization: Bearer \${FARADAY_INFERENCE_TOKEN:?Set the application credential}"` +
    (access ? ` \\\n  -H "CF-Access-Client-Id: \${CF_ACCESS_CLIENT_ID:?Set the approved service ID}" \\\n  -H "CF-Access-Client-Secret: \${CF_ACCESS_CLIENT_SECRET:?Set the approved service secret}"` : "");
  const curl = `curl --disable --proto '${local ? "=http" : "=https"}' --fail-with-body --noproxy '*' --retry 0`;
  const payload = JSON.stringify({model, messages: [{role: "user", content: "Replace with your approved request."}], max_tokens: limit}, null, 2);
  const headers = access ? '\n        "CF-Access-Client-Id": os.environ["CF_ACCESS_CLIENT_ID"],\n        "CF-Access-Client-Secret": os.environ["CF_ACCESS_CLIENT_SECRET"],' : "";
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
                    extra_headers={"Idempotency-Key": request_id, "X-Faraday-Queue-Seconds": "15"},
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
    call: `# Save approved input as request.json. Set and retain REQUEST_ID before sending.\n${curl} --max-time 145 \\\n  '${origin}/v1/chat/completions' \\\n${common} \\\n  -H "Content-Type: application/json" \\\n  -H "X-Faraday-Queue-Seconds: 15" \\\n  -H "Idempotency-Key: \${REQUEST_ID:?Set a fresh UUID}" \\\n  --data-binary @request.json`,
    status: `${curl} --max-time 15 \\\n  "${origin}/v1/inference/requests/\${REQUEST_ID:?Use the original request UUID}" \\\n${common}`,
    python,
  };
}

function inferenceQuickstartOptions() {
  const s = state.selected;
  return inferenceClientExamples(s.model, s.access, s.outputLimit);
}
function inferenceQuickstartHTML() {
  const s = state.selected, code = inferenceQuickstartOptions();
  const selected = s.language === "curl" ? code[s.step] : code.python;
  return `<section class="inference-quickstart"><div class="quickstart-options"><div class="run-status-filter" role="group" aria-label="Example language">${[["python", "Python"], ["curl", "cURL"]].map(([v, text]) => button(text, "inference-example-language", `data-value="${v}" aria-pressed="${s.language === v}"`, "")).join("")}</div>${button("Application access", "inference-access-list", "", "text-button")}</div><p class="hint">Use a scoped <code>FARADAY_INFERENCE_TOKEN</code> from your backend. The example contains no secret.</p><details class="quickstart-connection"><summary>Company access</summary><p class="hint">Browser sign-in does not connect a backend. Use these headers only with an approved machine-access route.</p>${button("Access headers: " + (s.access ? "on" : "off"), "inference-example-access", `aria-pressed="${s.access}"`)}<p class="hint">${s.access ? 'Set <code>CF_ACCESS_CLIENT_ID</code> and <code>CF_ACCESS_CLIENT_SECRET</code> in the backend environment.' : "No company access headers included."}</p></details>${s.language === "curl" ? `<nav class="console-tabs" aria-label="Request steps">${[["check", "1. Check access"], ["body", "2. Request JSON"], ["call", "3. Send"], ["status", "Check outcome"]].map(([v, text]) => button(text, "inference-example-step", `data-value="${v}" aria-pressed="${s.step === v}"`, "")).join("")}</nav>` : '<p class="hint">Running the file checks access. Only <code>--send</code> calls the model. Keep <code>REQUEST_ID</code> to check an interrupted attempt.</p>'}${s.language === "curl" && s.step === "body" ? '<p class="hint">Replace the input. Set <code>max_tokens</code> no higher than your access check allows.</p>' : ""}<pre class="code quickstart-code">${esc(selected)}</pre><div class="button-row">${button("Copy example", "inference-example-copy", "", "primary")}${button(s.language === "python" ? "Download Python file" : s.step === "body" ? "Download request.json" : "Download command", "inference-example-download")}</div><p class="hint">Sending can incur charges. Automatic retries are off. An existing request ID cannot replay a lost reply.</p><details class="quickstart-connection"><summary>Operator CLI</summary><pre class="code">${esc(`uv run faraday inference ask ${s.model} --input-file prompt.txt --dry-run\nuv run faraday inference ask ${s.model} --input-file prompt.txt`)}</pre></details></section>`;
}
function showInferenceQuickstart() {
  const endpoint = inferenceEndpoint(), model = state.inference.model;
  if (!endpoint || !model) {
    showDetail("Choose a model", "API", `<p>Add an endpoint or train a model, then open its API example.</p>${button("Add endpoint", "inference-setup", "", "primary")}`); return;
  }
  state.selected = {type: "inference-example", model, language: "python", step: "check", access: false,
    outputLimit: endpoint.config.limits?.max_output_tokens || 128};
  showDetail(`Use ${model}`, "API", inferenceQuickstartHTML());
}
async function inferenceQuickstartAction(action, b) {
  const s = state.selected;
  if (s?.type !== "inference-example") return;
  if (action === "inference-example-language" && ["python", "curl"].includes(b.dataset.value)) s.language = b.dataset.value;
  if (action === "inference-example-step" && ["check", "body", "call", "status"].includes(b.dataset.value)) s.step = b.dataset.value;
  if (action === "inference-example-access") {
    inferenceClientExamples(s.model, !s.access, s.outputLimit); s.access = !s.access;
  }
  const code = inferenceQuickstartOptions(), selected = s.language === "python" ? code.python : code[s.step];
  if (action === "inference-example-copy") {
    await navigator.clipboard.writeText(selected); notify("Example copied. No credential secret included."); return;
  }
  if (action === "inference-example-download") {
    const file = s.language === "python" ? "faraday_inference.py" : s.step === "body" ? "request.json" : `faraday-${s.step}.sh`;
    saveBlob(new Blob([selected + "\n"], {type: s.language === "curl" && s.step === "body" ? "application/json" : "text/plain"}), file); return;
  }
  $(".inference-quickstart").outerHTML = inferenceQuickstartHTML();
}

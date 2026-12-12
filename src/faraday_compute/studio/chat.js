"use strict";

// Keep prompts and replies in the page only. No automatic POST retries.
const byId = id => document.getElementById(id);
const form = document.querySelector("form");
const send = form.querySelector("button");
const model = byId("model"), input = byId("prompt"), transcript = byId("history");
const statusLine = byId("status"), check = byId("check");
let session, grant, pending = false, unknown = null, closed = false;

async function api(path, options = {}) {
  const response = await fetch("/v1/" + path, {
    credentials: "same-origin", redirect: "error", cache: "no-store",
    signal: AbortSignal.timeout(options.method ? 150000 : 15000), ...options,
  });
  if (!response.ok) {
    const error = new Error("Request unavailable");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function closeChat(message) {
  closed = true;
  transcript.replaceChildren();
  input.value = "";
  byId("workspace").hidden = byId("clear").hidden = true;
  byId("identity").textContent = "";
  byId("notice").textContent = message;
  byId("reopen").hidden = false;
}

const usd = value => "$" + Number(value).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 6});
function update() {
  const contract = grant.contracts.find(c => c.endpoint === model.value);
  const hold = contract.reserve_per_request_usd;
  byId("policy").textContent = usd(hold) + " reserved per request · Recording " + contract.recording.mode;
  byId("destination").textContent = [contract.model, contract.revision, contract.destination,
    contract.data_policy_ref, ...contract.recording.fields,
    contract.recording.retention_days ? contract.recording.retention_days + " days retention" : ""].filter(Boolean).join(" · ");
  byId("expiry").textContent = "Access ends " + new Date(grant.expires_at).toLocaleString();
  byId("remaining").textContent = grant.requests_remaining + " requests left";
  byId("allowance").textContent = usd(grant.available_usd) + " available";
  input.maxLength = grant.max_input_chars;
  model.disabled = input.disabled = byId("clear").disabled = pending;
  check.hidden = !unknown;
  const blocked = grant.status !== "active" || Number(grant.available_usd) < Number(hold);
  send.disabled = pending || !!unknown || blocked || !input.value.trim();
  byId("notice").textContent = blocked ? "This model needs a larger allowance or a new grant." : "";
}

async function refresh() {
  const current = await api("inference/credentials/self");
  if (grant && current.id !== grant.id) throw new Error("Access changed");
  if (!grant) {
    for (const contract of current.contracts) model.add(new Option(contract.endpoint, contract.endpoint));
  }
  grant = current;
  update();
}

function addTurn(question, response, receipt) {
  const article = document.createElement("article");
  for (const [tag, text] of [["strong", "You"], ["p", question], ["strong", model.value],
    ["p", response], ["strong", [receipt.elapsed_ms == null ? "" : receipt.elapsed_ms + " ms", receipt.id].filter(Boolean).join(" · ")]]) {
    const element = document.createElement(tag);
    element.textContent = text;
    article.append(element);
  }
  transcript.append(article);
  byId("clear").hidden = false;
  input.value = "";
  form.scrollIntoView({block: "nearest"});
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (closed || send.disabled) return;
  const id = crypto.randomUUID(), question = input.value;
  pending = true;
  update();
  statusLine.textContent = "Waiting for a reply…";
  try {
    const result = await api("chat/completions", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Faraday-CSRF": "1", "X-Faraday-Member": grant.id,
        "X-Faraday-Queue-Seconds": "15", "Idempotency-Key": id},
      body: JSON.stringify({model: model.value, messages: [{role: "user", content: question}]}),
    });
    if (closed) return;
    if (result.faraday.id !== id) throw new Error("Unexpected receipt");
    addTurn(question, result.choices[0].message.content, result.faraday);
    statusLine.textContent = "";
  } catch (error) {
    if ([401, 403].includes(error.status)) return closeChat("Your access changed. Reopen Studio.");
    if (error.status === 429) statusLine.textContent = "The model is busy or a limit was reached. Try again later.";
    else if ([413, 422].includes(error.status)) statusLine.textContent = "Shorten your message and try again.";
    else {
      unknown = id;
      statusLine.textContent = "No reply received. Check the request before sending again. " + id;
    }
  } finally {
    pending = false;
    if (!closed) {
      try { await refresh(); input.focus(); }
      catch { closeChat("Could not confirm access. Reopen Studio and check request " + id + " with your operator."); }
    }
  }
});

check.addEventListener("click", async () => {
  const id = unknown;
  check.disabled = true;
  try {
    const receipt = await api("inference/requests/" + id);
    if (closed || receipt.id !== id) return;
    statusLine.textContent = "Request " + id + " · " + receipt.status + ". The reply cannot be replayed.";
    if (["completed", "failed"].includes(receipt.status)) {
      unknown = null;
      input.value = "";
      await refresh();
    }
  } catch (error) {
    if ([401, 403].includes(error.status)) return closeChat("Your access changed. Reopen Studio.");
    statusLine.textContent = "Status unavailable. Ask your operator to check " + id + " before retrying.";
  } finally { check.disabled = false; }
});

byId("clear").addEventListener("click", () => {
  transcript.replaceChildren();
  byId("clear").hidden = true;
});
model.addEventListener("change", update);
input.addEventListener("input", update);
input.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!send.disabled) form.requestSubmit();
  }
});

async function openChat() {
  try {
    session = await api("session");
    const remaining = session.expires_at * 1000 - Date.now();
    if (session.method !== "cloudflare_access" || session.role !== "member" || !(remaining > 0))
      return closeChat("Use a company account with chat access.");
    setTimeout(() => closeChat("Your session ended. Reopen Studio."), Math.min(remaining, 2147483647));
    await refresh();
    if (closed) return;
    byId("identity").textContent = session.email;
    byId("workspace").hidden = false;
    input.focus();
  } catch { closeChat("Could not open chat. Check your company sign-in and model access."); }
}
window.addEventListener("pagehide", () => closeChat("Reopen Studio to continue."));
openChat();

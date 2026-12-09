"use strict";

const outcomeBasis = {
  system_record: "Reported from a system",
  human_feedback: "Human feedback",
  model_judgment: "Model judgment",
};

function traceOutcomes(r) {
  const items = r.outcomes?.items || [];
  const available = !["revoked", "expired"].includes(r.status);
  const permitted = r.body.consent?.fields.includes("outcomes");
  const replaced = new Set(
    items.map((item) => item.supersedes).filter(Boolean),
  );
  const changed =
    r.status === "approved" &&
    items.length &&
    r.review?.outcomes_digest !== r.outcomes.digest;
  const rows = items
    .map((item) => {
      const event = item.body,
        old = replaced.has(item.id);
      return `<article class="trace-outcome ${old ? "trace-outcome-replaced" : ""}"><div class="trace-outcome-heading"><strong>${esc(event.signal)}</strong><div class="detail-badges">${badge(event.value, event.value === "failure" ? "bad" : event.value === "success" ? "good" : "warn")}${old ? badge("Replaced") : ""}</div></div><p class="hint">${esc(outcomeBasis[event.basis])} · Observed ${esc(timestamp(event.observed_at))}</p>${event.note ? `<p class="trace-outcome-note">${esc(event.note)}</p>` : ""}<p class="trace-outcome-reference"><span>Evidence</span> ${esc(event.evidence_ref)}</p>${item.redactions ? `<p class="alert-box">${item.redactions} common-secret matches removed from this note. Check the source before using this evidence.</p>` : ""}<details><summary>Record details</summary>${kv(
        [
          ["Received", esc(timestamp(item.created_at))],
          ["Submitted by", esc(item.actor)],
          ["Outcome ID", esc(item.id)],
          ["Replaces", esc(item.supersedes || "No earlier outcome")],
        ],
      )}</details>${available && !old ? button("Correct outcome", "trace-outcome", `data-id="${esc(item.id)}"`, "text-button") : ""}</article>`;
    })
    .join("");
  return `<section class="trace-outcomes"><div class="trace-outcomes-heading"><div><span class="eyebrow">AFTER THE RESPONSE</span><h3>Later outcomes <span class="muted">· ${items.length}</span></h3></div>${available && permitted && items.length < 16 ? button("Add outcome", "trace-outcome") : ""}</div><p class="hint">Reported results from systems, people or models. Check the evidence before deciding what to train on.</p>${changed ? '<p class="alert-box" role="status">New evidence arrived after approval. The approved answer and its exports are unchanged. Review the results below; withdraw this trace if the answer should no longer be used.</p>' : ""}${rows || `<p class="method-note">${!available ? "Outcome content was removed with this trace." : permitted ? "No later results yet. Add a result here or send it from your application using this request’s trace ID." : "This trace was captured without permission for later outcomes. Enable Later outcomes for new captures in Add application."}</p>`}${available && items.length >= 16 ? '<p class="hint">This trace has reached its 16-outcome history limit.</p>' : ""}<p class="hint">Outcomes share this trace’s expiry. Corrections keep earlier records. Notes do not become training answers automatically.</p></section>`;
}

function recordTraceOutcome(replaces) {
  const r = state.selected.record;
  const previous = r.outcomes?.items.find((item) => item.id === replaces);
  const outcomeId = crypto.randomUUID();
  openForm(
    previous ? "Correct an outcome" : "Add a later outcome",
    "Record what happened after this response. The original answer and any training approval stay unchanged.",
    [
      {
        ...slugField(
          "signal",
          "Result being checked",
          previous?.body.signal || "",
        ),
        hint: "A consistent name, such as shipment-approved. Success or failure refers to this result.",
      },
      {
        name: "value",
        label: "Result",
        required: true,
        value: "",
        options: [
          { value: "", label: "Choose a result" },
          "success",
          "failure",
          "inconclusive",
        ],
      },
      {
        name: "basis",
        label: "Based on",
        required: true,
        value: "",
        options: [
          { value: "", label: "Choose the evidence source" },
          ...Object.entries(outcomeBasis).map(([value, label]) => ({
            value,
            label,
          })),
        ],
      },
      {
        name: "observed_at",
        label: "Observed at (UTC)",
        value: new Date().toISOString(),
        required: true,
        hint: "When this result occurred, in ISO format with a timezone. Keep this time unchanged when retrying.",
      },
      {
        name: "evidence_ref",
        label: "Evidence reference",
        required: true,
        maxLength: 1000,
        placeholder: "Event, feedback or review reference",
        hint: "Use a reference without secrets. This does not fetch or verify the source.",
      },
      {
        name: "note",
        label: "What happened",
        type: "textarea",
        maxLength: 4000,
        placeholder: "Describe the result using only approved fields.",
      },
    ],
    previous ? "Save correction" : "Save outcome",
    async (v) => {
      if (previous && v.signal !== previous.body.signal)
        throw new Error("A correction must keep the same result name.");
      const time = new Date(v.observed_at);
      if (
        !/([zZ]|[+-]\d{2}:\d{2})$/.test(v.observed_at) ||
        Number.isNaN(time.getTime())
      )
        throw new Error(
          "Use an ISO timestamp with a timezone, such as 2026-12-09T10:00:00Z.",
        );
      await post("/v1/trace-outcomes", {
        ...v,
        outcome_id: outcomeId,
        project: r.project,
        trace_id: r.trace_id,
        observed_at: time.toISOString(),
        ...(previous ? { supersedes: previous.id } : {}),
      });
      await showTrace(r.id);
      notify(
        previous
          ? "Correction saved. The earlier result remains in history."
          : "Outcome saved. Training approval is unchanged.",
      );
    },
    {
      extra: `<p class="method-note">${previous ? `Replaces ${esc(previous.body.signal)} (${esc(previous.body.value)}). ` : ""}Expires with the original trace on ${esc(timestamp(r.expires_at))}. Submission does not verify the business result.</p>`,
    },
  );
  if (previous) $("#action-form").elements.signal.readOnly = true;
}

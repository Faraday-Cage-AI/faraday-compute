"use strict";

// Never reconnect: a new request is an explicit, separately charged action.
async function readInferenceStream(response, requestId, model, onText, current) {
  const invalid = () => new Error("The reply stream was incomplete or invalid. Check the original request before trying again.");
  if (!response.headers.get("Content-Type")?.startsWith("text/event-stream") ||
      response.headers.get("X-Faraday-Request-ID") !== requestId || !response.body) throw invalid();
  const reader = response.body.getReader(), decoder = new TextDecoder("utf-8", {fatal: true});
  let line = "", data = [], eventChars = 0, textChars = 0, skipLf = false, bytes = 0;
  let text = "", finish = null, record = null, done = false;
  function event() {
    if (!data.length) return;
    const raw = data.join("\n"); data = []; eventChars = 0;
    if (raw === "[DONE]") {
      if (!finish || !record || record.status !== "completed") throw invalid();
      done = true;
      return;
    }
    let value;
    try { value = JSON.parse(raw); } catch { throw invalid(); }
    if (!value || typeof value !== "object") throw invalid();
    if (value.error) throw new Error("The model stream did not finish. Partial text is not a completed reply; inspect the request before another attempt.");
    if (value.id !== requestId || value.model !== model || value.object !== "chat.completion.chunk" ||
        !Array.isArray(value.choices) || value.choices.length > 1) throw invalid();
    if (value.faraday) {
      if (record || value.faraday.id !== requestId || value.faraday.streaming !== true) throw invalid();
      record = value.faraday;
    }
    if (!value.choices.length) {
      if (!finish || !("usage" in value)) throw invalid();
      return;
    }
    const choice = value.choices[0], delta = choice?.delta;
    if (choice?.index !== 0 || finish || !delta || typeof delta !== "object" ||
        (delta.role && delta.role !== "assistant") || delta.tool_calls || delta.function_call) throw invalid();
    if (delta.content != null) {
      if (typeof delta.content !== "string") throw invalid();
      textChars += [...delta.content].length;
      if (textChars > 128000) throw invalid();
      text += delta.content;
      if (delta.content) onText(text);
    }
    if (choice.finish_reason != null) {
      if (!["stop", "length", "content_filter"].includes(choice.finish_reason)) throw invalid();
      finish = choice.finish_reason;
    }
  }
  try {
    while (!done) {
      const chunk = await reader.read();
      if (!current()) throw new Error("The connection changed. This reply was discarded.");
      if (chunk.done) throw invalid();
      bytes += chunk.value.byteLength;
      if (bytes > 8 * 1024 * 1024) throw invalid();
      let decoded;
      try { decoded = decoder.decode(chunk.value, {stream: true}); } catch { throw invalid(); }
      for (const char of decoded) {
        if (done) break;
        if (skipLf && char === "\n") { skipLf = false; continue; }
        skipLf = false;
        if (char !== "\r" && char !== "\n") {
          line += char;
          if (line.length > 262144) throw invalid();
          continue;
        }
        skipLf = char === "\r";
        if (!line) event();
        else if (line.startsWith("data:")) {
          const value = line.slice(5).replace(/^ /, "");
          eventChars += value.length + 1;
          if (eventChars > 262144) throw invalid();
          data.push(value);
        }
        line = "";
      }
    }
    return {message: {role: "assistant", content: text}, record};
  } finally {
    try { await reader.cancel(); } catch {}
    reader.releaseLock();
  }
}

let inferencePaint = null;
function cancelInferencePaint() {
  if (inferencePaint != null) cancelAnimationFrame(inferencePaint);
  inferencePaint = null;
}
function queueInferencePaint() {
  if (inferencePaint != null) return;
  inferencePaint = requestAnimationFrame(() => {
    inferencePaint = null;
    if (state.page !== "inference" || !state.inference.pending) return;
    const scroll = $(".chat-scroll"), output = $("#inference-stream-text");
    const follow = scroll && scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 48;
    if (output) output.textContent = state.inference.partial?.content || "";
    const status = $("#inference-stream-status");
    if (status && state.inference.partial?.content) status.textContent = "Receiving reply…";
    if (follow) scroll.scrollTop = scroll.scrollHeight;
  });
}

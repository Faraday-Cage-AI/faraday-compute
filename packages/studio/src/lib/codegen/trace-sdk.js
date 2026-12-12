// @ts-check

/**
 * Capture policy issued with an application credential, as returned by the API.
 *
 * @typedef {{ consent?: { fields: string[] } | null } & Record<string, unknown>} TraceCapturePolicy
 */

/**
 * `metadata` records timing and outcome only, `tools` adds selected request, reply and
 * tool fields, and `outcomes` also reports a later business outcome. Other values fall
 * back to `metadata`.
 *
 * @typedef {"metadata" | "tools" | "outcomes"} TraceSdkMode
 */

/**
 * Builds the Python SDK setup for capturing traces from application code.
 *
 * @param {TraceSdkMode} [mode] Which synthetic workflow the example instruments.
 * @param {TraceCapturePolicy | null} [capture] Policy to embed inline; `null` reads `application-capture.json`.
 * @param {boolean} [recover] Add a local outbox so pending captures survive a restart.
 * @returns {string} Python source.
 */
export function traceSdkExample(
    mode = "metadata",
    capture = null,
    recover = false,
) {
    const policySetup = capture
        ? `policy = json.loads(r'''\n${JSON.stringify(capture, null, 2).replaceAll("'", "\\u0027")}\n''')`
        : `# Download the approved capture policy from Add application.
# Replace this filename with <application>-capture.json.
with open("application-capture.json") as policy_file:
    policy = json.load(policy_file)`;
    const workflow =
        mode === "outcomes"
            ? `# Enable Later outcomes in the approved capture policy.
# Persist the request UUID with the business record.
@orders.observe(
    trace_id=lambda order_id, request_id: request_id,
    input=lambda order_id, request_id: f"Can order {order_id} ship?",
    output=lambda answer: answer,
)
def check_order(order_id, request_id):
    return "No, it has a credit hold."  # Synthetic fixture.

# Run the fixture only with a synthetic capture policy.
if policy["evidence_kind"] == "synthetic":
    from datetime import datetime, timezone
    from uuid import uuid4

    request_id = uuid4()
    check_order("SO-1042", request_id)
    # Later, your event handler uses the same request UUID.
    # Persist outcome_id and observed_at with the event before retrying.
    event_id, event_time = uuid4(), datetime.now(timezone.utc)
    orders.outcome(
        trace_id=request_id, outcome_id=event_id,
        signal="shipment-approved", value="failure",
        basis="system_record", observed_at=event_time,
        evidence_ref="synthetic:shipment-event-1042",
        note="Shipment approval was denied because the credit hold remains.",
    )
# For customer data, replace the fixture and connect your approved event handler.`
            : mode === "tools"
              ? `# Select only the fields this workflow needs.
@orders.tool(
    name="erp.get_order",
    description="Read the order's credit status",
    arguments=lambda order_id: {"order_id": order_id},
    result=lambda order: {"credit_hold": order["credit_hold"]},
)
def get_order(order_id):
    return {"credit_hold": True}  # Synthetic fixture; replace with your code.

@orders.observe(
    input=lambda order_id: f"Can order {order_id} ship?",
    output=lambda answer: answer,
)
def check_order(order_id):
    order = get_order(order_id)
    return "No, it has a credit hold." if order["credit_hold"] else "Yes."

# Run the fixture only with a synthetic capture policy.
if policy["evidence_kind"] == "synthetic":
    check_order("SO-1042")
# For customer data, replace the fixture and call from your real workflow.`
              : `@orders.observe()
def check_order():
    return {"ready_to_ship": False, "reason": "credit_hold"}

# Run the fixture only with a synthetic capture policy.
if policy["evidence_kind"] == "synthetic":
    check_order()  # Timing and outcome only.
# For customer data, replace the fixture and call from your real workflow.`;
    return `import json, os
from faraday_compute.telemetry import TraceClient${recover ? ", TraceOutbox" : ""}

${policySetup}

traces = TraceClient(
    os.environ["FARADAY_TRACE_ORIGIN"],
    token_env="FARADAY_TRACE_TOKEN",${
        recover
            ? `
    # Stable private directory on an approved encrypted volume, one per worker.
    outbox=TraceOutbox(
        directory=os.environ["FARADAY_TRACE_OUTBOX"],
        storage_ref=os.environ["FARADAY_TRACE_STORAGE_REF"],
    ),`
            : ""
    }
    # For an approved Cloudflare service-access route, also set:
    # access_client_id_env="FARADAY_ACCESS_CLIENT_ID",
    # access_client_secret_env="FARADAY_ACCESS_CLIENT_SECRET",
)
orders = traces.workload(**policy)

${workflow}

traces.close()  # In a service, close once at process shutdown.
print(traces.stats())`;
}

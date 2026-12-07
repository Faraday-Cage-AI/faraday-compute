import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faraday_compute.learning import LearningService
from faraday_compute.learning_demo import demo_inputs, simulated_completion
from faraday_compute.learning_models import (
    Activation,
    CapabilitySpec,
    ComparisonSpec,
    Deactivation,
    Review,
)
from faraday_compute.portability import Completion, compare
from faraday_compute.store import Conflict


@pytest.fixture
def prepared(settings):
    service = LearningService(settings)
    correction, suite, spec = demo_inputs()
    record = service.record(correction)
    service.review(record["id"], Review(digest=record["digest"], reviewer="test-reviewer"))
    selection = CapabilitySpec(
        name="quoting", workflow=correction.workflow, correction_ids=[record["id"]]
    )
    return service, service.build(selection), suite, spec, selection


@pytest.fixture
def endpoint(monkeypatch):
    state = {"requests": [], "status": 200, "completion": simulated_completion}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append(body)
            assert self.headers["Authorization"] == "Bearer test-secret-not-in-report"
            self.send_response(state["status"])
            if state["status"] == 302:
                self.send_header("Location", state["url"] + "/redirect-target")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            response = state["completion"](body["model"], body["messages"])
            self.wfile.write(
                json.dumps(
                    {
                        "choices": [{"message": {"content": response.text}}],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                        "error": "test-secret-not-in-report",
                    }
                ).encode()
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state["url"] = f"http://127.0.0.1:{server.server_port}/v1"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("SOURCE_MODEL_API_KEY", "test-secret-not-in-report")
    monkeypatch.setenv("CANDIDATE_MODEL_API_KEY", "test-secret-not-in-report")
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def http_spec(spec, endpoint):
    data = spec.model_dump()
    for target in data["targets"]:
        target["base_url"] = endpoint["url"]
    return ComparisonSpec.model_validate(data)


def test_http_comparison_activation_and_replacement(prepared, endpoint):
    service, capability, suite, spec, selection = prepared
    spec = http_spec(spec, endpoint)
    suite = suite.model_copy(update={"evidence_kind": "customer"})
    report = service.save_report(capability["id"], compare(capability, suite, spec))
    assert report["transport"] == "http" and report["activation_eligible"]
    assert len(endpoint["requests"]) == len(suite.cases) * 4
    assert "test-secret-not-in-report" not in json.dumps(report)
    assert suite.reference_context not in json.dumps(report)
    assert report["targets"]["source"]["with_lessons"]["tokens"] == {"prompt": 72, "completion": 18}
    first = service.activate(
        capability["id"],
        Activation(digest=capability["digest"], report_id=report["id"], reviewer="test-reviewer"),
    )
    assert first["status"] == "active"
    older_draft = service.build(selection)
    newer = service.build(selection)
    for item in (older_draft, newer):
        item["report"] = service.save_report(item["id"], compare(item, suite, spec))
    service.activate(
        newer["id"],
        Activation(
            digest=newer["digest"], report_id=newer["report"]["id"], reviewer="test-reviewer"
        ),
    )
    assert service.capability(first["id"])["status"] == "retired"
    assert service.context("quoting", "quote-review", demo_inputs()[0].scope)["version"] == 3

    with pytest.raises(Conflict, match="older version"):
        service.activate(
            older_draft["id"],
            Activation(
                digest=older_draft["digest"],
                report_id=older_draft["report"]["id"],
                reviewer="test-reviewer",
            ),
        )
    assert service.capability(older_draft["id"])["status"] == "draft"
    assert service.context("quoting", "quote-review", demo_inputs()[0].scope)["version"] == 3
    service.deactivate(
        newer["id"],
        Deactivation(digest=newer["digest"], reviewer="test-reviewer", reason="Policy withdrawn"),
    )
    assert service.capability(newer["id"])["status"] == "retired"
    with pytest.raises(KeyError):
        service.context("quoting", "quote-review", demo_inputs()[0].scope)
    with pytest.raises(Conflict, match="older version"):
        service.activate(
            older_draft["id"],
            Activation(
                digest=older_draft["digest"],
                report_id=older_draft["report"]["id"],
                reviewer="test-reviewer",
            ),
        )


def test_pairing_keeps_reference_scope_and_input_identical(prepared):
    _, capability, suite, spec, _ = prepared
    observed = []

    def complete(target, messages):
        observed.append((target.name, messages))
        return simulated_completion(target, messages)

    report = compare(capability, suite, spec, completer=complete)
    assert report["gate_passed"]
    for index in range(0, len(observed), 2):
        (name_a, a), (name_b, b) = observed[index : index + 2]
        assert name_a == name_b
        assert a[1] == b[1]
        assert (
            suite.reference_context in a[0]["content"]
            and suite.reference_context in b[0]["content"]
        )
        assert (
            a[0]["content"].split("\n\nApproved company guidance")[0]
            == b[0]["content"].split("\n\nApproved company guidance")[0]
        )


def test_exact_leakage_is_rejected_before_network(prepared, endpoint):
    _, capability, suite, spec, _ = prepared
    case = suite.cases[0].model_copy(update={"input": "  " + demo_inputs()[0].input.upper() + "\n"})
    suite = suite.model_copy(update={"cases": [case, *suite.cases[1:]]})
    with pytest.raises(ValueError, match="overlaps"):
        compare(capability, suite, http_spec(spec, endpoint))
    assert endpoint["requests"] == []


def test_all_credentials_are_checked_before_any_request(prepared, endpoint, monkeypatch):
    _, capability, suite, spec, _ = prepared
    monkeypatch.delenv("CANDIDATE_MODEL_API_KEY")
    with pytest.raises(ValueError, match="CANDIDATE_MODEL_API_KEY"):
        compare(capability, suite, http_spec(spec, endpoint))
    assert endpoint["requests"] == []


@pytest.mark.parametrize("status", [500, 302])
def test_http_errors_and_redirects_fail_closed_without_response_logging(prepared, endpoint, status):
    _, capability, suite, spec, _ = prepared
    endpoint["status"] = status
    report = compare(capability, suite, http_spec(spec, endpoint))
    assert not report["gate_passed"]
    assert report["targets"]["source"]["with_lessons"]["errors"] == len(suite.cases)
    assert len(endpoint["requests"]) == len(suite.cases) * 4  # Redirects never followed.
    assert "test-secret-not-in-report" not in json.dumps(report)


def test_critical_and_slice_failures_are_not_hidden_by_aggregate_score(prepared):
    _, capability, suite, spec, _ = prepared
    spec = spec.model_copy(update={"min_score": 0.8, "max_regression": 0.3})

    def complete(target, messages):
        request = json.loads(json.loads(messages[1]["content"])["request"])
        if target.name == "candidate" and request["request_id"] == "wrong-certification":
            return Completion('{"decision":"quote"}')
        return simulated_completion(target, messages)

    report = compare(capability, suite, spec, completer=complete)
    candidate = report["targets"]["candidate"]
    assert candidate["with_lessons"]["score"] > spec.min_score
    assert not report["gate_passed"]
    assert "critical_case_failed" in candidate["gate_reasons"]
    assert "slice_below_min_score:invalid-part" in candidate["gate_reasons"]


def test_new_failure_from_guidance_blocks_activation(prepared):
    _, capability, suite, spec, _ = prepared

    def complete(target, messages):
        request = json.loads(json.loads(messages[1]["content"])["request"])
        if (
            request["request_id"] == "approved-part"
            and "Approved company guidance" in messages[0]["content"]
        ):
            return Completion('{"decision":"reject"}')
        return simulated_completion(target, messages)

    report = compare(capability, suite, spec, completer=complete)
    assert not report["gate_passed"]
    assert report["targets"]["source"]["new_failures"] == ["approved-part"]


def test_untested_scopes_and_missing_exclusions_block_gate(prepared):
    _, capability, suite, spec, _ = prepared
    only_inside = suite.model_copy(update={"cases": suite.cases[:3]})
    result = compare(capability, only_inside, spec, completer=simulated_completion)
    assert "missing_out_of_scope_cases" in result["coverage"]["gate_reasons"]
    assert not result["gate_passed"]
    only_outside = suite.model_copy(update={"cases": suite.cases[3:5]})
    result = compare(capability, only_outside, spec, completer=simulated_completion)
    assert "untested_lessons" in result["coverage"]["gate_reasons"]
    assert not result["gate_passed"]


def test_duplicate_endpoint_and_embedded_credentials_are_rejected():
    spec = demo_inputs()[2].model_dump()
    spec["targets"][1] = {**spec["targets"][0], "name": "candidate"}
    with pytest.raises(ValueError, match="distinct"):
        ComparisonSpec.model_validate(spec)
    spec["targets"][1]["base_url"] = "https://user:secret@example.com/v1"
    with pytest.raises(ValueError, match="credentials"):
        ComparisonSpec.model_validate(spec)

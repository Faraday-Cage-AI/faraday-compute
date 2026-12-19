"""The advisor sees only the reviewed schema. It cannot write or dispatch a second call."""

import json
from uuid import uuid4

import pytest
from test_inference import config
from test_inference import wire as _wire
from test_synthetic_suites import client

from faraday_compute.column_plan import Column, Selection
from faraday_compute.inference import InferenceService

wire = _wire
URL = "/v1/data/column-plan"
COLUMNS = [
    {"name": name, "present": 12, "distinct": count}
    for name, count in [
        ("Batch", 8),
        ("Question", 12),
        ("Disposition", 2),
        ("Rejected", 2),
        ("Demand", 8),
    ]
]


def test_column_agent_obeys_budget_and_never_receives_file_content(settings, wire):
    service = InferenceService(settings)
    endpoint = service.register(config(wire))
    service.close()
    spec = dict(
        model="test-model",
        request_id=str(uuid4()),
        approve_one_request=True,
        columns=COLUMNS,
        endpoint_digest=endpoint["digest"],
        budget_digest=endpoint["budget"]["digest"],
    )
    with client(settings) as api:
        for change in [
            dict(approve_one_request=False),
            dict(approve_one_request="true"),
            dict(rows=[{"answer": "canary"}]),
            dict(columns=COLUMNS + [COLUMNS[1]]),
            dict(columns=[{**COLUMNS[0], "name": "api_key"}, *COLUMNS[1:]]),
            dict(columns=[{**COLUMNS[0], "name": "test@example.net"}, *COLUMNS[1:]]),
            dict(columns=[{**COLUMNS[0], "values": ["canary"]}, *COLUMNS[1:]]),
            dict(columns=[{**COLUMNS[0], "distinct": 13}, *COLUMNS[1:]]),
        ]:
            assert api.post(URL, json=spec | change).status_code == 422
        for key in ("budget_digest", "endpoint_digest"):
            assert api.post(URL, json=spec | {key: "a" * 64}).status_code == 409
        assert not wire["requests"]
        wire["payload"] = {
            "choices": [
                {
                    "message": {
                        "content": '{"group":0,"prompt":1,"answer":2,"rejected":3,"extras":[4]}'
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": wire["usage"],
        }
        result = api.post(URL, json=spec)
        assert result.status_code == 200, result.text
        assert result.json() == dict(
            mapping=dict(
                group="Batch", prompt="Question", answer="Disposition", rejected="Rejected"
            ),
            extras=["Demand"],
            request_id=spec["request_id"],
            model_requests=1,
        )
        assert api.post(URL, json=spec).status_code >= 400
        assert len(wire["requests"]) == 1
        message = wire["requests"][0][1]["messages"][0]["content"]
        assert "canary" not in message and json.loads(message.splitlines()[-1]) == COLUMNS
        wire.pop("payload")
        invalid = api.post(URL, json=spec | dict(request_id=str(uuid4())))
        assert invalid.status_code == 422 and "private-answer" not in invalid.text
        assert len(wire["requests"]) == 2
        assert not api.get("/v1/data/workspace").json()["artifacts"]


@pytest.mark.parametrize(
    "patch",
    [
        dict(prompt=0),
        dict(prompt=3),
        dict(extras=[3]),
        dict(extras=[4, 4]),
        dict(group=99),
        dict(prompt=True),
        dict(answer=-1),
        dict(group=2),
        dict(rows=["bogus"]),
        dict(extras=[1]),
        dict(answer="2"),
    ],
)
def test_decline_ambiguous_or_unsafe_suggestion(patch):
    with pytest.raises(ValueError):
        Selection.model_validate(dict(group=0, prompt=1, answer=2) | patch).resolve(
            [Column(**c) for c in COLUMNS]
        )


@pytest.mark.parametrize("cap, expected", [(128, 128), (512, 512), (4096, 768)])
def test_column_advisor_keeps_one_call_within_endpoint_limits(settings, wire, cap, expected):
    service = InferenceService(settings)
    endpoint = service.register(config(wire, limits={"max_output_tokens": cap}))
    service.close()
    wire["finish_reason"] = "length"
    spec = dict(
        model="test-model",
        request_id=str(uuid4()),
        approve_one_request=True,
        columns=COLUMNS,
        endpoint_digest=endpoint["digest"],
        budget_digest=endpoint["budget"]["digest"],
    )
    with client(settings) as api:
        assert api.post(URL, json=spec).status_code == 422
        assert len(wire["requests"]) == 1
        assert wire["requests"][0][1]["max_tokens"] == expected

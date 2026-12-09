import io
import json
import ssl
from email.message import Message

import pytest
from test_aws_inference import aws as _aws
from test_aws_inference import chat, endpoint
from test_inference_stream import collect, event, wire_event

from faraday_compute import aws_inference, completion_stream
from faraday_compute.inference import InferenceService

aws = _aws


@pytest.mark.parametrize("private", [False, True])
def test_streaming_preserves_aws_identity_sigv4_and_private_connection(
    aws, settings, monkeypatch, private
):
    connections = []

    class Response(io.BytesIO):
        status = 200
        headers = Message()
        headers["Content-Type"] = "text/event-stream"

    class Connection:
        sock = None

        def __init__(self, host, *args, **kwargs):
            self.host, self.options = host, kwargs
            connections.append(self)

        def connect(self):
            pass

        def request(self, method, path, body, headers):
            self.method, self.path, self.body, self.headers = (
                method,
                path,
                json.loads(body),
                headers,
            )

        def getresponse(self):
            return Response(
                b"".join(
                    wire_event(v)
                    for v in [
                        event({"content": "AWS fixture text"}),
                        event(finish="stop"),
                        "[DONE]",
                    ]
                )
            )

        def close(self):
            pass

    monkeypatch.setattr(completion_stream.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(aws_inference, "PinnedHTTPSConnection", Connection)
    service = InferenceService(settings)
    service.register(endpoint(private=private))
    try:
        session = service.streams.start(chat().model_copy(update={"stream": True}))
        items = collect(session)
        assert items[-1] == "[DONE]" and service.request(session.id)["status"] == "completed"
        connection = connections[0]
        assert connection.host == "bedrock-runtime.us-east-1.amazonaws.com"
        assert (
            connection.path == "/openai/v1/chat/completions" and connection.body["stream"] is True
        )
        assert connection.headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")
        assert connection.headers["X-Amz-Security-Token"] == "token-canary"
        assert connection.options["context"].verify_mode == ssl.CERT_REQUIRED
        assert connection.options["context"].check_hostname
        if private:
            assert connection.options["address"] == "10.1.2.3"
        assert [call[1] for call in aws.calls][:2] == [
            "get_caller_identity",
            "get_foundation_model_availability",
        ]
    finally:
        service.close()


def test_wrong_aws_account_never_opens_a_stream(aws, settings, monkeypatch):
    aws.identity["Account"] = "999999999999"

    def forbidden(*args, **kwargs):
        raise AssertionError("Runtime transport must not open")

    monkeypatch.setattr(completion_stream.http.client, "HTTPSConnection", forbidden)
    service = InferenceService(settings)
    service.register(endpoint())
    try:
        session = service.streams.start(chat().model_copy(update={"stream": True}))
        collect(session)
        record = service.request(session.id)
        assert record["status"] == "failed" and record["failure_code"] == "aws_account"
        assert record["usage"] is None and record["budget"]["held_usd"] == "0.010000"
    finally:
        service.close()

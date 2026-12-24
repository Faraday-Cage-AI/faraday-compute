"""Keep the reviewed plan and the on-host connection check in sync."""

import re
from pathlib import Path

import pytest


@pytest.mark.parametrize("endpoint", ["ep-blue-123", "ep-blue-123.c-10"])
def test_private_endpoint_contract(monkeypatch, endpoint):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.studio.runtime_check import connection_url
    from deploy.aws.template import template

    pattern = template(private=True)["Parameters"]["DatabaseHost"]["AllowedPattern"]
    host = f"{endpoint}.us-east-2.aws.neon.tech"

    def uri(name):
        return (
            f"postgresql://faraday_compute:example@{name}:5432/faraday"
            "?sslmode=verify-full&sslrootcert=system&connect_timeout=7"
        )

    assert re.fullmatch(pattern, host)
    assert connection_url(uri(host), host) == uri(host)
    for invalid in (
        host.replace("123", "123-pooler"),
        host + ".example.org",
        "localhost",
        "db.test.us-east-2.rds.amazonaws.com",
        "127.0.0.1",
        host + "?hostaddr=127.0.0.1",
    ):
        assert not re.fullmatch(pattern, invalid)
        with pytest.raises(ValueError):
            connection_url(uri(invalid), invalid)


def test_preflight_requires_client_tls(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    import psycopg

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.studio.runtime_check import verify

    def connect(url, *, ssl_min_protocol_version):
        assert ssl_min_protocol_version == "TLSv1.2"
        return nullcontext(SimpleNamespace(pgconn=SimpleNamespace(ssl_in_use=False)))

    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(ValueError, match="encrypted connection"):
        verify("unused")

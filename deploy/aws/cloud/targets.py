"""Read-only capability checks. No credential leaves its provider or appears in the response."""

import http.client
import json
import os
import re
import ssl
from contextlib import closing

from botocore.exceptions import ClientError

from .access import aws

PARAMS = {"modal": "/faraday/studio/modal", "shadeform": "/faraday/studio/shadeform"}
MAX_SIZE = 4 * 1024**2
# Keep the exact deployed function names and region allowlist before attaching proxy tokens.
MODAL_SUFFIX = r"(?:\.us-east)?\.modal\.run"
MODAL_PROBE = r"[a-z0-9][a-z0-9-]{0,37}--faraday-probe-check" + MODAL_SUFFIX


def parameter(provider):
    try:
        row = aws("ssm").get_parameter(Name=PARAMS[provider], WithDecryption=True)["Parameter"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ParameterNotFound":
            return None
        raise
    if row["Type"] != "SecureString":
        raise ValueError("Expected SecureString")
    return json.loads(row["Value"])


def read(host, path, headers, *, body=None):
    # Use a fixed TLS destination. Never follow redirects or forward auth headers.
    with closing(
        http.client.HTTPSConnection(host, timeout=5, context=ssl.create_default_context())
    ) as connection:
        connection.request("POST" if body else "GET", path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            return response.status, {}
        if response.headers.get_content_type() != "application/json":
            raise ValueError("Unexpected media type")
        data = response.read(MAX_SIZE + 1)
        if len(data) > MAX_SIZE:
            raise ValueError("Too much data")
        return response.status, json.loads(data)


def credential(key):
    if not isinstance(key, str) or not re.fullmatch("[!-~]{8,1024}", key):
        raise ValueError("Invalid credential")
    return key


def post_probe(host, headers):
    return read(
        host, "/", {**headers, "Content-Type": "application/json"}, body=b'{"action":"health"}'
    )[0]


def modal(config):
    if "host" not in config:
        region = config["region"]
        if region not in ("us-west", "eu-west"):
            raise ValueError("Unsupported region")
        key = credential(config["key"])
        secret = credential(config["secret"])
        status, data = read(
            f"inference.{region}.modal.direct",
            "/v1/models",
            {"Authorization": f"Bearer {key}.{secret}"},
        )
        if status != 200 or not isinstance(data.get("data"), list):
            raise ValueError("Model catalog unavailable")
        count = len(data["data"])
        return dict(
            status="catalog",
            detail=f"{count} accessible models in {region}. Inference test pending.",
        )
    host = config["host"]
    from .providers import MODAL

    if re.fullmatch(MODAL, host):
        if post_probe(host, {}) != 401:
            raise ValueError("Proxy authorization is required")
        status, result = read(
            host,
            "/",
            {
                "Modal-Key": credential(config["key"]),
                "Modal-Secret": credential(config["secret"]),
                "Content-Type": "application/json",
            },
            body=b'{"action":"health"}',
        )
        if status != 200 or result.get("service") != "faraday-batch":
            raise ValueError("Batch control unavailable")
        return dict(
            status="authenticated",
            detail="Private batch controller verified. Check job eligibility.",
        )
    if not re.fullmatch(MODAL_PROBE, host):
        raise ValueError("Unknown Modal host")
    if read(host, "/", {})[0] != 401:
        raise ValueError("Proxy authorization is required")
    status, data = read(
        host,
        "/",
        {"Modal-Key": credential(config["key"]), "Modal-Secret": credential(config["secret"])},
    )
    if status != 200 or data != {"service": "faraday-probe", "version": 1, "gpu": False}:
        raise ValueError("Unexpected Modal probe")
    return dict(
        status="authenticated", detail="Private CPU probe verified. This check uses no GPU."
    )


def single_nvidia_gpu(row):
    """Match both catalog representations before admitting a CUDA worker."""
    cfg = row.get("configuration")
    if not isinstance(cfg, dict):
        return None
    gpu = cfg.get("gpu_type")
    count = cfg.get("num_gpus")
    root_count = row.get("num_gpus", count)
    vendor = cfg.get("gpu_manufacturer")
    if (
        not isinstance(vendor, str)
        or vendor.strip().lower() != "nvidia"
        or not isinstance(gpu, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}", gpu)
        or gpu.upper().startswith(("CPU", "GAUDI"))
        or row.get("gpu_type", gpu) != gpu
        or type(count) is not int
        or type(root_count) is not int
        or count != 1
        or root_count != count
    ):
        return None
    return gpu


def verified_price(cents, offer):
    """An optional regional override must agree with the reviewed whole cents."""
    price = offer.get("hourly_price")
    return (
        type(cents) is int
        and cents > 0
        and (price is None or (type(price) is int and price == cents))
    )


def shadeform(config):
    status, data = read(
        "api.shadeform.ai",
        "/v1/instances/types?available=true",
        {"X-API-KEY": credential(config["key"])},
    )
    if status != 200 or not isinstance(data.get("instance_types"), list):
        raise ValueError("Invalid catalog")
    available = set()
    for row in data["instance_types"]:
        gpu = single_nvidia_gpu(row)
        if gpu and any(
            x.get("available") is True and x.get("rental_type") == "on_demand"
            for x in row.get("availability") or []
        ):
            available.add(gpu)
    return dict(
        status="catalog",
        detail=f"{len(available)} single-GPU NVIDIA types listed on demand. Rental test pending.",
        gpus=sorted(available),
    )


def check(provider, probe=False):
    try:
        if provider == "modal" and os.getenv("MODAL_CHECK"):
            if not probe:
                return dict(status="configured", detail="Private Modal workspace check configured.")
            result = aws("lambda").invoke(
                FunctionName=os.environ["MODAL_CHECK"], Payload=b'{"action":"identity"}'
            )
            with closing(result["Payload"]) as body:
                data = json.loads(body.read(256))
            if (
                result.get("FunctionError")
                or data != {"verified": True}
                or data["verified"] is not True
            ):
                raise ValueError("Wrong Modal workspace")
            return dict(status="authenticated", detail="Modal workspace verified through AWS.")
        if not probe:
            metadata = aws("ssm").get_parameter(Name=PARAMS[provider], WithDecryption=False)[
                "Parameter"
            ]
            if metadata["Type"] != "SecureString":
                raise ValueError("Invalid credential storage")
            return dict(status="configured", detail="Credentials stored. Check access before use.")
        config = parameter(provider)
        if config is None:
            return dict(status="missing", detail="Add a private connection in AWS.")
        return {"modal": modal, "shadeform": shadeform}[provider](config)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ParameterNotFound":
            return dict(status="missing", detail="Add a private connection in AWS.")
        return dict(status="unverified", detail="Cannot read the connection in AWS.")
    except Exception:
        return dict(
            status="unverified", detail="Check the stored configuration and provider permissions."
        )


def handler(event, context):
    """Run checks in a private function. The API and MCP roles cannot read SSM."""
    if (
        not isinstance(event, dict)
        or set(event) != {"probe"}
        or event["probe"] not in (None, *PARAMS)
    ):
        return {"error": "Unsupported check"}
    return {provider: check(provider, provider == event["probe"]) for provider in PARAMS}

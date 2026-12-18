"""Confirm a single Modal workspace. No arguments, jobs, endpoint URLs or proxies."""

import json
import os

from .access import aws


def workspace(token):
    from modal.client import Client
    from modal.workspace import Workspace

    client = Client.from_credentials(token["token_id"], token["token_secret"])
    try:
        current = Workspace.from_context(client=client)
        current.hydrate()
        return current.name
    finally:
        client.close()


def handler(event, context):
    if event != {"action": "identity"}:
        return {"verified": False}
    try:
        expected = os.environ["WORKSPACE"]
        item = aws("ssm").get_parameter(
            Name=f"/faraday/studio/modal-{expected}-deploy", WithDecryption=True
        )["Parameter"]
        if item["Type"] == "SecureString" and workspace(json.loads(item["Value"])) == expected:
            return {"verified": True}
    except Exception:
        # Never forward an SDK exception, profile metadata or provider response.
        pass
    return {"verified": False}

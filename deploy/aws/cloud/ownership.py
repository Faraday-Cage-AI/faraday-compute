"""One regional claim per full GPU and one permanent record per provider rental.

Only the trusted pool controller can call this code. GPU workers and request handlers
never choose the table, allocation metadata or tenant. No writes on the inference path.
"""

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass


class OwnershipError(RuntimeError):
    """Keep the rental quarantined until ownership and teardown can be reconciled."""


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def rental_key(grant):
    return "rental#" + digest([grant.provider, grant.resource_id])


def device_key(grant):
    # A full-device identifier must be stable across providers and workspaces.
    return "device#" + grant.device_sha256


def key(identifier):
    return {"pk": {"S": identifier}}


@dataclass(frozen=True)
class Claim:
    registry: object
    token: str
    grants: tuple

    def includes(self, grant):
        return grant in self.grants

    def confirm_release(self, grant):
        """Called only after the trusted transport confirms the original rental is gone."""
        if not self.includes(grant):
            raise OwnershipError("Allocation mismatch")
        self.registry.finish(grant, self.token)


class Registry:
    """All controllers in a fleet must use the same regional table, without TTL or replicas."""

    def __init__(self, client, table_arn):
        if (
            not re.fullmatch(
                r"arn:aws:dynamodb:us-east-1:[0-9]{12}:table/faraday-gpu-owners(?:-qual-[a-f0-9]{12})?",
                table_arn,
            )
            or client.meta.region_name != "us-east-1"
        ):
            raise ValueError("Expected the primary GPU ownership table")
        self.db = client
        self.table = table_arn

    @classmethod
    def production(cls, account):
        """Called by the operator with its pinned control-plane AWS account."""
        from .access import aws

        return cls(
            aws("dynamodb"), f"arn:aws:dynamodb:us-east-1:{account}:table/faraday-gpu-owners"
        )

    def read(self, identifier):
        return self.db.get_item(TableName=self.table, Key=key(identifier), ConsistentRead=True).get(
            "Item"
        )

    def acquire(self, grants):
        grants = tuple(grants)
        if (
            not 1 <= len(grants) <= 3
            or len({g.scope for g in grants}) != 1
            or len({g.provider for g in grants}) != len(grants)
            or len({g.device_sha256 for g in grants}) != len(grants)
            or any(g.capacity_type != "on_demand" for g in grants)
        ):
            raise ValueError("Expected distinct on-demand GPUs for one workspace")
        token = uuid.uuid4().hex
        items = []
        for g in grants:
            for identifier in (rental_key(g), device_key(g)):
                record = {
                    **key(identifier),
                    "claim": {"S": token},
                    "binding": {"S": digest(asdict(g))},
                    "state": {"S": "active"},
                    # For incident review only. Expiry never frees hardware.
                    "expires": {"N": str(g.expires_at)},
                }
                items.append(record)
        writes = [
            {
                "Put": {
                    "TableName": self.table,
                    "Item": item,
                    "ConditionExpression": "attribute_not_exists(pk)",
                }
            }
            for item in items
        ]
        try:
            self.db.transact_write_items(TransactItems=writes, ClientRequestToken=token)
        except Exception:
            # Lost response or competing owner. Never adopt even an identical grant
            # from another controller. Recover only this exact transaction.
            try:
                if all(self.read(i["pk"]["S"]) == i for i in items):
                    return Claim(self, token, grants)
            except Exception:
                pass
            raise OwnershipError("GPU ownership could not be established") from None
        return Claim(self, token, grants)

    def finish(self, grant, token):
        expected = digest(asdict(grant))
        common = dict(
            TableName=self.table,
            ConditionExpression="#state = :active AND #claim = :claim AND binding = :binding",
            ExpressionAttributeNames={"#state": "state", "#claim": "claim"},
            ExpressionAttributeValues={
                ":active": {"S": "active"},
                ":claim": {"S": token},
                ":binding": {"S": expected},
            },
        )
        mark = dict(
            common,
            Key=key(rental_key(grant)),
            UpdateExpression="SET #state = :released",
            ExpressionAttributeValues={
                **common["ExpressionAttributeValues"],
                ":released": {"S": "released"},
            },
        )
        remove = dict(common, Key=key(device_key(grant)))
        try:
            self.db.transact_write_items(TransactItems=[{"Update": mark}, {"Delete": remove}])
        except Exception:
            # A later occupant may now own the device. Only inspect the permanent receipt.
            try:
                row = self.read(rental_key(grant))
                if (
                    row
                    and row.get("claim") == {"S": token}
                    and row.get("binding") == {"S": expected}
                    and row.get("state") == {"S": "released"}
                ):
                    return
            except Exception:
                pass
            raise OwnershipError("GPU release not confirmed") from None

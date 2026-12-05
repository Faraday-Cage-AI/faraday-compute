import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    tenant: str = "demo"
    token: str = ""
    context: str = ""
    apply_enabled: bool = False
    network_policy_verified: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            data_dir=Path(os.getenv("FARADAY_DATA_DIR", ".faraday")),
            tenant=os.getenv("FARADAY_TENANT", "demo"),
            token=os.getenv("FARADAY_API_TOKEN", ""),
            context=os.getenv("FARADAY_KUBE_CONTEXT", ""),
            apply_enabled=os.getenv("FARADAY_APPLY_ENABLED", "false").lower() == "true",
            network_policy_verified=(
                os.getenv("FARADAY_NETWORK_POLICY_VERIFIED", "false").lower() == "true"
            ),
        )

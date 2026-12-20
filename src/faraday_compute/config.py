import os
import re
from dataclasses import dataclass, field
from pathlib import Path


def database_url_from_env() -> str:
    """``FARADAY_DATABASE_URL``, or the contents of ``FARADAY_DATABASE_URL_FILE``."""
    url = os.getenv("FARADAY_DATABASE_URL", "").strip()
    url_file = os.getenv("FARADAY_DATABASE_URL_FILE", "").strip()
    if not url_file:
        return url
    if url:
        raise ValueError("Set either FARADAY_DATABASE_URL or FARADAY_DATABASE_URL_FILE, not both")
    # The connection string carries a password. Never include its value in errors.
    try:
        with Path(url_file).open() as stream:
            url = stream.read(4097)
    except UnicodeError:
        raise ValueError("Database URL file must contain UTF-8 text") from None
    if len(url) > 4096:
        raise ValueError("Database URL file exceeds 4096 characters")
    return url.strip()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    tenant: str = "demo"
    token: str = ""
    context: str = ""
    apply_enabled: bool = False
    network_policy_verified: bool = False
    access_team: str = ""
    access_audience: str = ""
    access_emails: tuple[str, ...] = ()
    studio_origin: str = ""
    workflow_engine: str = "recorded"
    managed_profile: Path | None = None
    local_lora_python: Path | None = None
    local_dataset_lora: bool = False
    private_mcp: bool = False
    private_mcp_desktop: bool = False
    archive_usd_per_gib_month: str | None = None
    database_url: str = field(default_factory=database_url_from_env, repr=False)
    database_schema: str = field(
        default_factory=lambda: os.getenv("FARADAY_DATABASE_SCHEMA", "").strip() or "home"
    )

    def __post_init__(self):
        if self.archive_usd_per_gib_month is not None and not re.fullmatch(
            r"(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?", self.archive_usd_per_gib_month
        ):
            raise ValueError("Use a nonnegative decimal USD rate per GiB-month for archives")
        if self.workflow_engine not in {"recorded", "harbor"}:
            raise ValueError("FARADAY_WORKFLOW_ENGINE must be recorded or harbor")
        if not re.fullmatch(r"home|ws_[0-9a-f]{16}|tmp_[0-9a-f]{16}", self.database_schema):
            raise ValueError("Invalid workspace database schema")

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.getenv("FARADAY_API_TOKEN", "")
        token_file = os.getenv("FARADAY_API_TOKEN_FILE", "")
        if token_file:
            if token:
                raise ValueError("Set either FARADAY_API_TOKEN or FARADAY_API_TOKEN_FILE, not both")
            # Read only the explicitly configured secret. Never include its value in errors.
            try:
                with Path(token_file).open() as stream:
                    token = stream.read(4097)
            except UnicodeError:
                raise ValueError("Operator token file must contain UTF-8 text") from None
            if len(token) > 4096:
                raise ValueError("Operator token file exceeds 4096 characters")
            token = token.strip()
        return cls(
            data_dir=Path(os.getenv("FARADAY_DATA_DIR", ".faraday")),
            archive_usd_per_gib_month=os.getenv("FARADAY_ARCHIVE_USD_PER_GIB_MONTH") or None,
            tenant=os.getenv("FARADAY_TENANT", "demo"),
            token=token,
            context=os.getenv("FARADAY_KUBE_CONTEXT", ""),
            apply_enabled=os.getenv("FARADAY_APPLY_ENABLED", "false").lower() == "true",
            network_policy_verified=(
                os.getenv("FARADAY_NETWORK_POLICY_VERIFIED", "false").lower() == "true"
            ),
            access_team=os.getenv("FARADAY_ACCESS_TEAM", "").strip(),
            access_audience=os.getenv("FARADAY_ACCESS_AUDIENCE", "").strip(),
            access_emails=tuple(
                value.strip().lower()
                for value in os.getenv("FARADAY_ACCESS_EMAILS", "").split(",")
                if value.strip()
            ),
            studio_origin=os.getenv("FARADAY_STUDIO_ORIGIN", "").strip(),
            workflow_engine=os.getenv("FARADAY_WORKFLOW_ENGINE", "recorded").strip(),
            private_mcp=os.getenv("FARADAY_PRIVATE_MCP") == "true",
            local_dataset_lora=os.getenv("FARADAY_LOCAL_DATASET_LORA") == "true",
            local_lora_python=Path(os.environ["FARADAY_LOCAL_LORA_PYTHON"])
            if os.getenv("FARADAY_LOCAL_LORA_PYTHON")
            else None,
            managed_profile=Path(os.environ["FARADAY_MANAGED_PROFILE"])
            if os.getenv("FARADAY_MANAGED_PROFILE")
            else None,
        )

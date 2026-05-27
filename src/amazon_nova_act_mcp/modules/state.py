"""Server state — computed once at startup, immutable thereafter.

This module owns the canonical answers to:
- What auth mode are we in? (API key vs IAM)
- Are AWS services available? (for AgentCore, S3)
- What are the resolved settings?

All other modules should call get_state() instead of re-probing env vars or credentials.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any

LOGGER = logging.getLogger(__name__)


# =============================================================================
# Auth mode enum
# =============================================================================


class AuthMode(str, Enum):
    """Nova Act authentication mode."""

    API_KEY = "api_key"
    IAM = "iam"


class BrowserMode(str, Enum):
    """Browser mode for start_browse() tool."""

    ANY = "any"  # Auto-decide: probe first, pick best backend
    LOCAL = "local"  # Force local headless browser
    LOCAL_HEADED = "local_headed"  # Force local browser with visible window (debugging)
    LOCAL_SYSTEM_DEFAULT = "local_system_default"  # Local browser with user's Chrome profile (auth)
    AGENTCORE = "agentcore"  # Force cloud browser (anti-bot bypass)


# =============================================================================
# Server state (frozen after startup)
# =============================================================================


@dataclass(frozen=True)
class ServerState:
    """Immutable snapshot of the server's resolved configuration.

    Computed once by initialize(), then accessed via get_state().
    Defaults here are the canonical source — not duplicated elsewhere.
    """

    # -- Nova Act auth (mutually exclusive) --
    auth_mode: AuthMode
    api_key: str | None = None

    # -- AWS services (independent of auth_mode) --
    aws_region: str = "us-east-1"
    aws_profile: str = "default"
    aws_available: bool = False

    # -- Nova Act model --
    model_id: str = "nova-act-latest"
    workflow_definition_name: str = "nova-act-mcp-default"

    # -- AgentCore (requires aws_available + role ARN) --
    agentcore_available: bool = False
    agentcore_missing: tuple[str, ...] = ()
    prefer_agentcore: bool = False
    agentcore_region: str = "us-east-1"
    agentcore_browser_name: str = "ActBrowserWebBotAuth"
    agentcore_browser_id: str | None = None
    agentcore_execution_role_arn: str | None = None
    agentcore_network_mode: str = "PUBLIC"
    agentcore_session_timeout_seconds: int = 3600

    # -- Browser defaults --
    logs_directory: str | None = None
    record_video: bool = False
    probe_timeout: int = 30
    verify_ssl: bool = True
    goto_timeout: int = 120
    start_retries: int = 2
    ignore_https_errors: bool = True
    user_agent: str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

    # -- Local browser configuration --
    local_browser_configured: bool = False

    # -- Content truncation --
    max_content_chars: int = 50_000

    # -- Toolsets --
    active_toolsets: tuple[str, ...] = ()


# =============================================================================
# Auth detection
# =============================================================================


def has_aws_credentials(
    aws_region: str | None = None,
    aws_profile: str | None = None,
) -> bool:
    """Check if valid AWS credentials are available via boto3.

    This is the one canonical credential probe. All modules should
    call this instead of rolling their own boto3 check.
    """
    import boto3

    from amazon_nova_act_mcp.modules.settings import get_aws_profile, get_aws_region

    try:
        session = boto3.Session(
            region_name=aws_region or get_aws_region(),
            profile_name=aws_profile or get_aws_profile(),
        )
        creds = session.get_credentials()
        if creds is None:
            return False
        frozen = creds.get_frozen_credentials()
        return bool(frozen.access_key and frozen.secret_key)
    except Exception:
        return False


def select_auth_mode(
    has_api_key: bool,
    has_aws_creds: bool,
) -> AuthMode:
    """Select authentication mode based on available credentials.

    Priority: API key > IAM.
    Raises ValueError if no auth is configured.
    """
    if has_api_key:
        return AuthMode.API_KEY
    if has_aws_creds:
        return AuthMode.IAM
    raise ValueError(
        "No auth configured. Run 'amazon-nova-act-mcp --configure' to set up "
        "an API key, or 'amazon-nova-act-mcp --configure-aws' for IAM auth."
    )


# =============================================================================
# Module-level state
# =============================================================================

_state: ServerState | None = None


def get_state() -> ServerState:
    """Get the current server state. Raises if called before initialize()."""
    if _state is None:
        raise RuntimeError(
            "Server state not initialized. Call state.initialize() before using the server."
        )
    return _state


def initialize(toolsets: list[str] | None = None) -> ServerState:
    """Evaluate all settings and credentials once. Call at startup.

    Reads env vars via settings.get_*(), probes AWS credentials,
    determines auth mode, and logs a summary.

    Raises ValueError if no auth is configured.
    """
    global _state  # noqa: PLW0603

    from amazon_nova_act_mcp.modules.local_browser import sync_chrome_profile
    from amazon_nova_act_mcp.modules.settings import (
        get_agentcore_browser_id,
        get_agentcore_browser_name,
        get_agentcore_execution_role_arn,
        get_agentcore_network_mode,
        get_agentcore_region,
        get_agentcore_session_timeout_seconds,
        get_api_key,
        get_aws_profile,
        get_aws_region,
        get_goto_timeout,
        get_ignore_https_errors,
        get_local_browser_configured,
        get_logs_directory,
        get_max_content_chars,
        get_model_id,
        get_prefer_agentcore,
        get_probe_timeout,
        get_record_video,
        get_start_retries,
        get_sync_chrome_profile_on_startup,
        get_user_agent,
        get_verify_ssl,
        get_workflow_definition_name,
        has_api_key,
    )

    if get_sync_chrome_profile_on_startup():
        success, message = sync_chrome_profile()
        if success:
            LOGGER.info("Runtime Chrome profile sync completed: %s", message)
        else:
            LOGGER.warning("Runtime Chrome profile sync failed: %s", message)

    # Resolve all settings from env vars
    api_key = get_api_key()
    api_key_present = has_api_key()
    aws_region = get_aws_region()
    aws_profile = get_aws_profile()
    aws_creds = has_aws_credentials(aws_region, aws_profile)

    # Auth mode (raises if neither is configured)
    auth_mode = select_auth_mode(api_key_present, aws_creds)

    # AgentCore availability
    agentcore_role_arn = get_agentcore_execution_role_arn()
    agentcore_missing: list[str] = []
    if not agentcore_role_arn:
        agentcore_missing.append("execution_role_arn")
    if not aws_creds:
        agentcore_missing.append("aws_credentials")
    agentcore_available = len(agentcore_missing) == 0

    state = ServerState(
        auth_mode=auth_mode,
        api_key=api_key if auth_mode == AuthMode.API_KEY else None,
        aws_region=aws_region,
        aws_profile=aws_profile,
        aws_available=aws_creds,
        model_id=get_model_id(),
        workflow_definition_name=get_workflow_definition_name(),
        agentcore_available=agentcore_available,
        agentcore_missing=tuple(agentcore_missing),
        prefer_agentcore=get_prefer_agentcore(),
        agentcore_region=get_agentcore_region(),
        agentcore_browser_name=get_agentcore_browser_name(),
        agentcore_browser_id=get_agentcore_browser_id(),
        agentcore_execution_role_arn=agentcore_role_arn,
        agentcore_network_mode=get_agentcore_network_mode(),
        agentcore_session_timeout_seconds=get_agentcore_session_timeout_seconds(),
        logs_directory=get_logs_directory(),
        record_video=get_record_video(),
        probe_timeout=get_probe_timeout(),
        verify_ssl=get_verify_ssl(),
        goto_timeout=get_goto_timeout(),
        start_retries=get_start_retries(),
        ignore_https_errors=get_ignore_https_errors(),
        user_agent=get_user_agent(),
        local_browser_configured=get_local_browser_configured(),
        max_content_chars=get_max_content_chars(),
        active_toolsets=tuple(toolsets or []),
    )

    _state = state
    _log_summary(state)
    return state


def _log_summary(state: ServerState) -> None:
    """Log the resolved server state at startup."""
    aws_detail = f"available ({state.aws_region} / {state.aws_profile})" if state.aws_available else "not configured"
    ac_detail = "available" if state.agentcore_available else f"not configured (missing: {', '.join(state.agentcore_missing)})"
    local_browser_detail = "configured" if state.local_browser_configured else "not configured"

    LOGGER.info("Nova Act MCP Server")
    LOGGER.info("  Auth: %s", state.auth_mode.value)
    LOGGER.info("  AWS services: %s", aws_detail)
    LOGGER.info("  AgentCore: %s", ac_detail)
    LOGGER.info("  Local browser: %s", local_browser_detail)
    LOGGER.info("  Model: %s", state.model_id)

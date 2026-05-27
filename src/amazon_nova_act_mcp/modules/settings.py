"""Centralized settings and configuration for Nova Act MCP Server.

This module provides:
1. Explicit getter functions for all settings (get_model_id, get_aws_region, etc.)
2. Centralized env var names and defaults
3. Shared constants for both server and setup wizard

Usage:
    from amazon_nova_act_mcp.modules.settings import (
        get_model_id,
        get_aws_region,
        get_aws_profile,
        ENV_API_KEY,
        DEFAULT_MODEL_ID,
    )
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


# =============================================================================
# Environment Variable Names
# =============================================================================

# Core authentication
ENV_API_KEY = "NOVA_ACT_API_KEY"

# AWS configuration — we use the standard AWS env vars directly.
# boto3 already handles AWS_DEFAULT_REGION internally, so we don't need it.
# Users who need a server-specific override can set these in the MCP server's
# env config block, which is scoped to the server process.
ENV_AWS_REGION = "AWS_REGION"
ENV_AWS_PROFILE = "AWS_PROFILE"

# Nova Act settings
ENV_MODEL_ID = "NOVA_ACT_MODEL_ID"
ENV_WORKFLOW_DEFINITION_NAME = "NOVA_ACT_WORKFLOW_DEFINITION_NAME"
ENV_LOGS_DIRECTORY = "NOVA_ACT_LOGS_DIRECTORY"
ENV_RECORD_VIDEO = "NOVA_ACT_RECORD_VIDEO"

# Browser settings
ENV_PROBE_TIMEOUT = "NOVA_ACT_PROBE_TIMEOUT"
ENV_VERIFY_SSL = "NOVA_ACT_VERIFY_SSL"
ENV_GOTO_TIMEOUT = "NOVA_ACT_GOTO_TIMEOUT"
ENV_START_RETRIES = "NOVA_ACT_START_RETRIES"
ENV_IGNORE_HTTPS_ERRORS = "NOVA_ACT_IGNORE_HTTPS_ERRORS"
ENV_USER_AGENT = "NOVA_ACT_USER_AGENT"
ENV_SYNC_CHROME_PROFILE_ON_STARTUP = "NOVA_ACT_SYNC_CHROME_PROFILE_ON_STARTUP"

# S3 export
ENV_S3_EXPORT_BUCKET = "NOVA_ACT_S3_EXPORT_BUCKET"

# AgentCore settings
ENV_PREFER_AGENTCORE = "NOVA_ACT_PREFER_AGENTCORE"
ENV_AGENTCORE_REGION = "NOVA_ACT_AGENTCORE_REGION"
ENV_AGENTCORE_BROWSER_NAME = "NOVA_ACT_AGENTCORE_BROWSER_NAME"
ENV_AGENTCORE_BROWSER_ID = "NOVA_ACT_AGENTCORE_BROWSER_ID"
ENV_AGENTCORE_EXECUTION_ROLE_ARN = "NOVA_ACT_AGENTCORE_EXECUTION_ROLE_ARN"
ENV_AGENTCORE_NETWORK_MODE = "NOVA_ACT_AGENTCORE_NETWORK_MODE"
ENV_AGENTCORE_SESSION_TIMEOUT_SECONDS = "NOVA_ACT_AGENTCORE_SESSION_TIMEOUT_SECONDS"


# =============================================================================
# Default Values
# =============================================================================

DEFAULT_MODEL_ID = "nova-act-latest"
DEFAULT_AWS_REGION = "us-east-1"
DEFAULT_AWS_PROFILE = "default"
DEFAULT_WORKFLOW_DEFINITION_NAME = "nova-act-mcp-default"
DEFAULT_CHROME_USER_DATA_DIR = Path.home() / ".nova-act" / "chrome-profile"
DEFAULT_BROWSER_BACKEND = "local"

# AgentCore defaults
DEFAULT_AGENTCORE_BROWSER_NAME = "ActBrowserWebBotAuth"
DEFAULT_AGENTCORE_NETWORK_MODE = "PUBLIC"
DEFAULT_AGENTCORE_SESSION_TIMEOUT_SECONDS = 3600

# Browser defaults
DEFAULT_PROBE_TIMEOUT = 30
DEFAULT_VERIFY_SSL = True
DEFAULT_GOTO_TIMEOUT = 120
DEFAULT_START_RETRIES = 2
DEFAULT_IGNORE_HTTPS_ERRORS = True
DEFAULT_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# Session configuration
IDLE_TTL_SECONDS = 30 * 60
SWEEP_INTERVAL_SECONDS = 60
ARTIFACT_ROOT = Path("/tmp/nova-act-mcp-artifacts")

# Content truncation
ENV_MAX_CONTENT_CHARS = "NOVA_ACT_MAX_CONTENT_CHARS"
DEFAULT_MAX_CONTENT_CHARS = 50_000



# =============================================================================
# Internal Resolution Helpers
# =============================================================================


def _resolve_str(explicit: str | None, env_names: list[str], default: str) -> str:
    """Resolve a string setting from explicit value, env vars, or default."""
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    for env_name in env_names:
        value = os.getenv(env_name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default


def _resolve_optional_str(explicit: str | None, env_names: list[str]) -> str | None:
    """Resolve an optional string setting from explicit value or env vars."""
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    for env_name in env_names:
        value = os.getenv(env_name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _resolve_bool(explicit: bool | None, env_names: list[str], default: bool) -> bool:
    """Resolve a boolean setting from explicit value, env vars, or default."""
    if isinstance(explicit, bool):
        return explicit
    for env_name in env_names:
        value = os.getenv(env_name)
        if not isinstance(value, str):
            continue
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def _resolve_int(explicit: int | None, env_names: list[str], default: int) -> int:
    """Resolve an integer setting from explicit value, env vars, or default."""
    if isinstance(explicit, int):
        return explicit
    for env_name in env_names:
        value = os.getenv(env_name)
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            return int(value.strip())
        except ValueError:
            continue
    return default


# =============================================================================
# Core Settings Getters
# =============================================================================


def get_api_key(explicit: str | None = None) -> str | None:
    """Get Nova Act API key.

    Priority: explicit > NOVA_ACT_API_KEY > None
    """
    return _resolve_optional_str(explicit, [ENV_API_KEY])


def has_api_key() -> bool:
    """Check if an API key is configured."""
    key = get_api_key()
    return bool(key and key.strip())


def get_model_id(explicit: str | None = None) -> str:
    """Get model ID for Nova Act.

    Priority: explicit > NOVA_ACT_MODEL_ID > "nova-act-latest"
    """
    return _resolve_str(explicit, [ENV_MODEL_ID], DEFAULT_MODEL_ID)


def get_aws_region(explicit: str | None = None) -> str:
    """Get AWS region.

    Priority: explicit > AWS_REGION > "us-east-1"
    """
    return _resolve_str(explicit, [ENV_AWS_REGION], DEFAULT_AWS_REGION)


def detect_aws_region(explicit: str | None = None) -> str | None:
    """Detect AWS region without applying defaults.

    Returns None if no explicit value or env var is set.
    Also checks AWS_DEFAULT_REGION as a fallback.
    """
    return _resolve_optional_str(explicit, [ENV_AWS_REGION, "AWS_DEFAULT_REGION"])


def get_aws_profile(explicit: str | None = None) -> str:
    """Get AWS profile name.

    Priority: explicit > AWS_PROFILE > "default"
    """
    return _resolve_str(explicit, [ENV_AWS_PROFILE], DEFAULT_AWS_PROFILE)


def detect_aws_profile(explicit: str | None = None) -> str | None:
    """Detect AWS profile without applying defaults.

    Returns None if no explicit value or env var is set.
    """
    return _resolve_optional_str(explicit, [ENV_AWS_PROFILE])


def get_workflow_definition_name(explicit: str | None = None) -> str:
    """Get workflow definition name for IAM auth.

    Priority: explicit > NOVA_ACT_WORKFLOW_DEFINITION_NAME > "nova-act-mcp-default"
    """
    return _resolve_str(explicit, [ENV_WORKFLOW_DEFINITION_NAME], DEFAULT_WORKFLOW_DEFINITION_NAME)


def get_logs_directory(explicit: str | None = None) -> str | None:
    """Get logs directory path.

    Priority: explicit > NOVA_ACT_LOGS_DIRECTORY > None
    """
    return _resolve_optional_str(explicit, [ENV_LOGS_DIRECTORY])


def get_record_video(explicit: bool | None = None) -> bool:
    """Get video recording preference.

    Priority: explicit > NOVA_ACT_RECORD_VIDEO > False
    """
    return _resolve_bool(explicit, [ENV_RECORD_VIDEO], False)


def get_prefer_agentcore(explicit: bool | None = None) -> bool:
    """Check if AgentCore is preferred over local browser.

    Priority: explicit > NOVA_ACT_PREFER_AGENTCORE > False
    """
    return _resolve_bool(explicit, [ENV_PREFER_AGENTCORE], False)


# =============================================================================
# S3 Export Settings
# =============================================================================


def get_s3_export_bucket(explicit: str | None = None) -> str | None:
    """Get S3 export bucket name for workflow definitions.

    Priority: explicit > NOVA_ACT_S3_EXPORT_BUCKET > None
    """
    return _resolve_optional_str(explicit, [ENV_S3_EXPORT_BUCKET])


# =============================================================================
# AgentCore Settings Getters
# =============================================================================


def get_agentcore_region(explicit: str | None = None) -> str:
    """Get AgentCore region. Falls back to AWS region if not set.

    Priority: explicit > NOVA_ACT_AGENTCORE_REGION > (AWS region)
    """
    result = _resolve_optional_str(explicit, [ENV_AGENTCORE_REGION])
    return result if result else get_aws_region()


def get_agentcore_browser_name(explicit: str | None = None) -> str:
    """Get AgentCore browser name.

    Priority: explicit > NOVA_ACT_AGENTCORE_BROWSER_NAME > "ActBrowserWebBotAuth"
    """
    return _resolve_str(explicit, [ENV_AGENTCORE_BROWSER_NAME], DEFAULT_AGENTCORE_BROWSER_NAME)


def get_agentcore_browser_id(explicit: str | None = None) -> str | None:
    """Get AgentCore browser ID (optional, to reuse existing browser).

    Priority: explicit > NOVA_ACT_AGENTCORE_BROWSER_ID > None
    """
    return _resolve_optional_str(explicit, [ENV_AGENTCORE_BROWSER_ID])


def get_agentcore_execution_role_arn(explicit: str | None = None) -> str | None:
    """Get AgentCore execution role ARN.

    Priority: explicit > NOVA_ACT_AGENTCORE_EXECUTION_ROLE_ARN > None
    """
    return _resolve_optional_str(explicit, [ENV_AGENTCORE_EXECUTION_ROLE_ARN])


def get_agentcore_network_mode(explicit: str | None = None) -> str:
    """Get AgentCore network mode.

    Priority: explicit > NOVA_ACT_AGENTCORE_NETWORK_MODE > "PUBLIC"
    """
    return _resolve_str(explicit, [ENV_AGENTCORE_NETWORK_MODE], DEFAULT_AGENTCORE_NETWORK_MODE)


def get_agentcore_session_timeout_seconds(explicit: int | None = None) -> int:
    """Get AgentCore session timeout in seconds.

    Priority: explicit > NOVA_ACT_AGENTCORE_SESSION_TIMEOUT_SECONDS > 3600
    """
    return _resolve_int(explicit, [ENV_AGENTCORE_SESSION_TIMEOUT_SECONDS], DEFAULT_AGENTCORE_SESSION_TIMEOUT_SECONDS)


# =============================================================================
# Compound Helpers
# =============================================================================


def get_boto_session_kwargs(
    aws_region: str | None = None,
    aws_profile: str | None = None,
) -> dict[str, Any]:
    """Get kwargs for boto3.Session() with resolved region and profile."""
    return {
        "region_name": get_aws_region(aws_region),
        "profile_name": get_aws_profile(aws_profile),
    }


# =============================================================================
# Browser Settings Getters
# =============================================================================


def get_probe_timeout(explicit: int | None = None) -> int:
    """Get probe timeout in seconds.

    Priority: explicit > NOVA_ACT_PROBE_TIMEOUT > 30
    """
    return _resolve_int(explicit, [ENV_PROBE_TIMEOUT], DEFAULT_PROBE_TIMEOUT)


def get_verify_ssl(explicit: bool | None = None) -> bool:
    """Get SSL verification preference.

    Priority: explicit > NOVA_ACT_VERIFY_SSL > True
    """
    return _resolve_bool(explicit, [ENV_VERIFY_SSL], DEFAULT_VERIFY_SSL)


def get_goto_timeout(explicit: int | None = None) -> int:
    """Get go_to_url timeout in seconds.

    Priority: explicit > NOVA_ACT_GOTO_TIMEOUT > 120
    """
    return _resolve_int(explicit, [ENV_GOTO_TIMEOUT], DEFAULT_GOTO_TIMEOUT)


def get_start_retries(explicit: int | None = None) -> int:
    """Get start page retries count.

    Priority: explicit > NOVA_ACT_START_RETRIES > 2
    """
    return _resolve_int(explicit, [ENV_START_RETRIES], DEFAULT_START_RETRIES)


def get_ignore_https_errors(explicit: bool | None = None) -> bool:
    """Get ignore HTTPS errors preference.

    Priority: explicit > NOVA_ACT_IGNORE_HTTPS_ERRORS > True
    """
    return _resolve_bool(explicit, [ENV_IGNORE_HTTPS_ERRORS], DEFAULT_IGNORE_HTTPS_ERRORS)


def get_user_agent(explicit: str | None = None) -> str:
    """Get user agent string.

    Priority: explicit > NOVA_ACT_USER_AGENT > default Chrome UA
    """
    return _resolve_str(explicit, [ENV_USER_AGENT], DEFAULT_USER_AGENT)


def get_sync_chrome_profile_on_startup(explicit: bool | None = None) -> bool:
    """Check if Chrome profile sync should run during server startup.

    Priority: explicit > NOVA_ACT_SYNC_CHROME_PROFILE_ON_STARTUP > False
    """
    return _resolve_bool(explicit, [ENV_SYNC_CHROME_PROFILE_ON_STARTUP], False)


def get_max_content_chars(explicit: int | None = None) -> int:
    """Get max content chars before truncation.

    Priority: explicit > NOVA_ACT_MAX_CONTENT_CHARS > 50000
    """
    return _resolve_int(explicit, [ENV_MAX_CONTENT_CHARS], DEFAULT_MAX_CONTENT_CHARS)


# =============================================================================
# Local Browser Configuration
# =============================================================================


def get_local_browser_configured() -> bool:
    """Check if local browser has been configured.

    Returns True if the Chrome profile directory exists at ~/.nova-act/chrome-profile.
    This directory is created by --configure-local-browser.
    """
    return DEFAULT_CHROME_USER_DATA_DIR.exists()

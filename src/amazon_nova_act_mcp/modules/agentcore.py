"""AgentCore browser support for Nova Act MCP Server.

This module handles Bedrock AgentCore browser sessions, which provide
cloud-hosted browsers with anti-bot capabilities.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

import boto3

# Lazy import - only loaded when AgentCore is actually used
# from bedrock_agentcore.tools.browser_client import BrowserClient

from amazon_nova_act_mcp.modules.settings import (
    DEFAULT_AGENTCORE_BROWSER_NAME,
    DEFAULT_AGENTCORE_NETWORK_MODE,
    DEFAULT_AGENTCORE_SESSION_TIMEOUT_SECONDS,
    get_agentcore_execution_role_arn,
    get_aws_profile,
    get_aws_region,
)

LOGGER = logging.getLogger(__name__)

# Trust policy for AgentCore execution role
AGENTCORE_TRUST_POLICY = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
            "Action": "sts:AssumeRole",
        }
    ],
}


@dataclass
class AgentCoreBrowserConfig:
    """Configuration for AgentCore browser backend."""

    region_name: str
    browser_name: str = DEFAULT_AGENTCORE_BROWSER_NAME
    browser_id: str | None = None
    execution_role_arn: str | None = None
    enable_web_bot_auth: bool = True
    network_mode: str = DEFAULT_AGENTCORE_NETWORK_MODE
    session_timeout_seconds: int = DEFAULT_AGENTCORE_SESSION_TIMEOUT_SECONDS


def ensure_browser_definition(
    region_name: str,
    browser_name: str,
    browser_id: str | None,
    execution_role_arn: str | None,
    enable_web_bot_auth: bool,
    network_mode: str,
    aws_profile: str | None = None,
) -> tuple[str, bool]:
    """Ensure an AgentCore browser definition exists, creating one if needed.

    Returns:
        Tuple of (browser_id, was_created)
    """
    if browser_id and browser_id.strip():
        return browser_id.strip(), False

    session = boto3.Session(region_name=region_name, profile_name=aws_profile)
    client = session.client("bedrock-agentcore-control")

    # Search for existing browser with matching name
    next_token: str | None = None
    while True:
        list_kwargs: dict[str, Any] = {}
        if next_token:
            list_kwargs["nextToken"] = next_token
        response = client.list_browsers(**list_kwargs)
        for summary in response.get("browserSummaries", []):
            if summary.get("name") == browser_name and summary.get("browserId"):
                return str(summary["browserId"]), False
        next_token = response.get("nextToken")
        if not next_token:
            break

    # No existing browser found - create one
    if not execution_role_arn or not execution_role_arn.strip():
        raise ValueError(
            "agentcore_execution_role_arn is required to create an AgentCore browser definition. "
            "Run `amazon-nova-act-mcp --configure` to create or select a role, "
            "or set NOVA_ACT_AGENTCORE_EXECUTION_ROLE_ARN."
        )

    create_response = client.create_browser(
        name=browser_name,
        description=f"Browser for {browser_name}",
        networkConfiguration={"networkMode": network_mode},
        executionRoleArn=execution_role_arn.strip(),
        clientToken=str(uuid.uuid4()),
        browserSigning={"enabled": enable_web_bot_auth},
    )
    created_browser_id = create_response.get("browserId")
    if not created_browser_id:
        raise RuntimeError("create_browser succeeded without returning browserId")
    return str(created_browser_id), True


def start_browser_session(
    region_name: str,
    browser_id: str,
    session_timeout_seconds: int,
    session_name: str,
) -> tuple[str, str, dict[str, str]]:
    """Start an AgentCore browser session.

    BrowserClient reads AWS_PROFILE from the process environment, which is
    set by the MCP client config at server startup. No env mutation needed.

    Returns:
        Tuple of (session_id, cdp_ws_url, cdp_headers)
    """
    from bedrock_agentcore.tools.browser_client import BrowserClient

    browser_client = BrowserClient(region_name)
    response = browser_client.data_plane_client.start_browser_session(
        browserIdentifier=browser_id,
        name=session_name,
        sessionTimeoutSeconds=session_timeout_seconds,
    )
    browser_client.identifier = response["browserIdentifier"]
    browser_client.session_id = response["sessionId"]
    ws_url, headers = browser_client.generate_ws_headers()

    return str(response["sessionId"]), str(ws_url), dict(headers)


def stop_browser_session(
    region_name: str, browser_id: str, session_id: str
) -> None:
    """Stop an AgentCore browser session."""
    from bedrock_agentcore.tools.browser_client import BrowserClient

    browser_client = BrowserClient(region_name)
    browser_client.data_plane_client.stop_browser_session(
        browserIdentifier=browser_id,
        sessionId=session_id,
    )


async def shutdown_for_backend_details(backend_details: dict[str, Any]) -> None:
    """Shutdown AgentCore session from backend_details dict."""
    region_name = backend_details.get("agentcore_region")
    browser_id = backend_details.get("agentcore_browser_id")
    session_id = backend_details.get("agentcore_session_id")
    if not isinstance(region_name, str) or not isinstance(browser_id, str) or not isinstance(session_id, str):
        return
    try:
        await asyncio.to_thread(stop_browser_session, region_name, browser_id, session_id)
    except Exception:  # noqa: BLE001
        LOGGER.exception("Failed to stop AgentCore browser session %s", session_id)


def create_execution_role(
    role_name: str,
    aws_region: str,
    aws_profile: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Create an IAM execution role for AgentCore browser.

    Args:
        role_name: Name for the IAM role
        aws_region: AWS region
        aws_profile: AWS profile to use
        dry_run: If True, only preview what would be created

    Returns:
        Dict with status, role_arn, and other details
    """
    session = boto3.Session(region_name=aws_region, profile_name=aws_profile)
    iam_client = session.client("iam")
    sts_client = session.client("sts")

    # Get account ID for the ARN
    account_id = sts_client.get_caller_identity()["Account"]
    expected_arn = f"arn:aws:iam::{account_id}:role/{role_name}"

    # Check if role already exists
    try:
        existing_role = iam_client.get_role(RoleName=role_name)
        return {
            "status": "exists",
            "message": f"Role '{role_name}' already exists",
            "role_arn": existing_role["Role"]["Arn"],
            "role_name": role_name,
            "created": False,
            "dry_run": dry_run,
            "hint": "Use this role_arn with session_create_agentcore(agentcore_execution_role_arn=...)",
        }
    except iam_client.exceptions.NoSuchEntityException:
        pass  # Role doesn't exist, proceed

    if dry_run:
        return {
            "status": "preview",
            "message": "Dry run - no changes made. Set dry_run=False to create the role.",
            "would_create": {
                "role_name": role_name,
                "role_arn": expected_arn,
                "trust_policy": AGENTCORE_TRUST_POLICY,
            },
            "dry_run": True,
            "hint": "Run 'amazon-nova-act-mcp --configure' to create the role",
        }

    # Actually create the role
    response = iam_client.create_role(
        RoleName=role_name,
        AssumeRolePolicyDocument=json.dumps(AGENTCORE_TRUST_POLICY),
        Description="Execution role for Nova Act MCP AgentCore browser sessions",
    )

    return {
        "status": "created",
        "message": f"Successfully created role '{role_name}'",
        "role_arn": response["Role"]["Arn"],
        "role_name": role_name,
        "created": True,
        "dry_run": False,
        "hint": "Use this role_arn with session_create_agentcore(agentcore_execution_role_arn=...)",
    }


def has_configuration() -> tuple[bool, list[str]]:
    """Check if AgentCore is properly configured.

    Delegates to ServerState (computed once at startup).

    Returns:
        Tuple of (is_configured, list_of_missing_items)
    """
    from amazon_nova_act_mcp.modules.state import get_state

    state = get_state()
    return state.agentcore_available, list(state.agentcore_missing)
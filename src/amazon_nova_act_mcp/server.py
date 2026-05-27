"""Nova Act MCP Server - Tool definitions.

This module defines the MCP tools exposed to clients. For CLI entry point,
see __main__.py. Implementation details are in separate modules:
- state.py: Server state (computed once at startup)
- session.py: Browser session management
- probe.py: URL probing and triage
- settings.py: Env var resolution (used by state.py and setup_wizard.py)
- agentcore.py: Bedrock AgentCore browser support

Tools (in order):
  start_browse       Entry point - access URL, auto-creates session if needed
  act                Execute browser actions via natural language
  act_get            Execute + extract with format=text|json
  go_to_url          Navigate directly to URL without LLM call
  get_page_content   Return current page content as text or html
  screenshot         Capture screenshot to local path
  session_close      Terminate browser and cleanup
  session_list       List active sessions (debugging)
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from amazon_nova_act_mcp.modules import agentcore
from amazon_nova_act_mcp.modules.probe import ProbeReason, probe_url_impl
from amazon_nova_act_mcp.modules.session import (
    capture_screenshot,
    get_current_url,
    get_page_html,
    get_page_text,
    invoke_act,
    navigate_to_url,
    session_manager,
    truncate_content,
)
from amazon_nova_act_mcp.modules.settings import IDLE_TTL_SECONDS
from amazon_nova_act_mcp.modules.state import BrowserMode, get_state
from amazon_nova_act_mcp.modules.toolsets import get_toolset

mcp = FastMCP("amazon-nova-act-mcp")


# =============================================================================
# 1. start_browse - Entry point for URL access
# =============================================================================


@mcp.tool()
async def start_browse(
    url: str,
    intent: str,
    browser_mode: BrowserMode = BrowserMode.ANY,
) -> dict[str, Any]:
    """Access a URL. Fast HTTP fetch first, browser fallback if needed.

    This is the main entry point for all URL access. It automatically:
    - Tries fast HTTP fetch first (10x faster than browser)
    - Falls back to browser if the page needs JavaScript or is blocked
    - Picks the right browser backend (local vs cloud) based on the situation

    BROWSER MODES (in order of speed, fastest first):
    - ANY (default): Auto-decide. Tries HTTP first, then local browser, then AgentCore if needed.
    - LOCAL: Local headless browser. Fast, handles JavaScript. Good for most sites.
    - LOCAL_HEADED: Local browser with visible window (for debugging).
    - LOCAL_SYSTEM_DEFAULT: Local browser with your Chrome profile (for sites requiring login).
    - AGENTCORE: Cloud browser with anti-bot bypass. Slower, use only for bot-protected sites.

    AUTO-DECISION LOGIC (when using ANY mode):
    - JavaScript required → LOCAL browser (fast)
    - Bot detection (Cloudflare, CAPTCHA) → AGENTCORE (anti-bot bypass)
    - Login required → LOCAL_SYSTEM_DEFAULT (uses your Chrome session)

    RETURNS:
    - content: The page content
    - session_id: If a browser was needed, use this for follow-up act()/act_get() calls
    - method: "http_fetch" or "browser"

    FOLLOW-UP:
    - If session_id is returned, use act() or act_get() to interact with the page
    - Call session_close(session_id) when done
    """
    state = get_state()
    await session_manager.ensure_sweeper()

    # Determine if we should try HTTP probe first
    should_probe = browser_mode == BrowserMode.ANY

    probe_result = None
    reason: ProbeReason | None = None

    if should_probe:
        probe_result = await probe_url_impl(
            url=url,
            intent=intent,
            timeout_s=state.probe_timeout,
            verify_ssl=state.verify_ssl,
        )

        # If HTTP fetch succeeded, return content directly
        if probe_result.get("mode") == "complete":
            raw_content = probe_result.get("answer", "")
            # Get the text artifact path from probe (already saved)
            artifacts = probe_result.get("artifacts", {})
            content_path = artifacts.get("text")

            # Truncate if needed - probe already saved artifacts
            truncation = truncate_content(
                content=raw_content,
                max_chars=state.max_content_chars,
                save_path=None,  # Probe already saved to artifacts
            )

            return {
                "status": "ok",
                "content": truncation["content"],
                "content_truncated": truncation["truncated"],
                "full_content_path": content_path if truncation["truncated"] else None,
                "content_length": truncation["content_length"],
                "session_id": None,
                "method": "http_fetch",
                "url": url,
                "final_url": probe_result.get("final_url", url),
                "metadata": probe_result.get("metadata", {}),
            }

        # HTTP fetch needs browser fallback
        reason = probe_result.get("reason_enum", ProbeReason.UNKNOWN)

    # Determine which browser backend to use
    use_agentcore = False
    use_chrome_profile = False
    headless = True

    if browser_mode == BrowserMode.AGENTCORE:
        use_agentcore = True
    elif browser_mode == BrowserMode.LOCAL_SYSTEM_DEFAULT:
        use_chrome_profile = True
        headless = False  # Must be headed for auth prompts
    elif browser_mode == BrowserMode.LOCAL_HEADED:
        headless = False
    elif browser_mode == BrowserMode.LOCAL:
        pass  # Default local headless
    elif browser_mode == BrowserMode.ANY:
        # Auto-decide based on probe result:
        # - Bot detection (cloudflare, captcha, access_denied) → AgentCore
        # - Auth required → Chrome profile (local browser with login session)
        # - JavaScript/SPA → Local headless browser (falls through to default)
        if reason in (ProbeReason.CLOUDFLARE_CHALLENGE, ProbeReason.CAPTCHA_REQUIRED, ProbeReason.ACCESS_DENIED):
            if state.agentcore_available:
                use_agentcore = True
            else:
                return {
                    "status": "error",
                    "error": f"Site blocked ({reason.value}) but AgentCore not configured. Run: amazon-nova-act-mcp --configure-aws",
                    "reason": reason.value,
                    "session_id": None,
                }
        elif reason == ProbeReason.AUTH_REQUIRED:
            if state.local_browser_configured:
                use_chrome_profile = True
            else:
                return {
                    "status": "error",
                    "error": "Login required but local browser not configured. Run: amazon-nova-act-mcp --configure-local-browser",
                    "reason": reason.value,
                    "session_id": None,
                }
        # JAVASCRIPT_REQUIRED and SPA_DETECTED fall through to local headless browser

    # Create the appropriate session
    try:
        if use_agentcore:
            if not state.agentcore_available:
                return {
                    "status": "error",
                    "error": f"AgentCore not configured. Missing: {', '.join(state.agentcore_missing)}. Run: amazon-nova-act-mcp --configure-aws",
                    "session_id": None,
                }

            agentcore_config = agentcore.AgentCoreBrowserConfig(
                region_name=state.agentcore_region,
                browser_name=state.agentcore_browser_name,
                browser_id=state.agentcore_browser_id,
                execution_role_arn=state.agentcore_execution_role_arn,
                enable_web_bot_auth=True,
                network_mode=state.agentcore_network_mode,
                session_timeout_seconds=state.agentcore_session_timeout_seconds,
            )

            runtime = await session_manager.create_session(
                starting_page_url=url,
                headless=headless,
                browser_backend="agentcore",
                agentcore_config=agentcore_config,
            )
        else:
            # Local browser
            if state.prefer_agentcore:
                return {
                    "status": "error",
                    "error": "NOVA_ACT_PREFER_AGENTCORE is set but local browser was requested. Use browser_mode=AGENTCORE or unset the env var.",
                    "session_id": None,
                }

            runtime = await session_manager.create_session(
                starting_page_url=url,
                headless=headless,
                ignore_https_errors=state.ignore_https_errors,
                go_to_url_timeout_s=state.goto_timeout,
                start_page_retries=state.start_retries,
                user_agent=state.user_agent,
                use_default_chrome_browser=use_chrome_profile,
                logs_directory=state.logs_directory,
                record_video=state.record_video,
                browser_backend="local",
                agentcore_config=None,
            )

        # Get page content
        raw_content = await get_page_text(runtime)

        # Truncate if needed, save full content to session artifact dir
        truncation = truncate_content(
            content=raw_content,
            max_chars=state.max_content_chars,
            save_path=runtime.artifact_dir / "page_content.txt" if len(raw_content) > state.max_content_chars else None,
        )

        return {
            "status": "ok",
            "content": truncation["content"],
            "content_truncated": truncation["truncated"],
            "full_content_path": truncation["full_content_path"],
            "content_length": truncation["content_length"],
            "session_id": runtime.session_id,
            "method": "browser",
            "browser_backend": runtime.browser_backend,
            "url": url,
            "final_url": get_current_url(runtime.nova),
            "reason": reason.value if reason else None,
            "note": "Session created. Use act()/act_get() for interactions, then session_close() when done.",
        }

    except Exception as exc:  # noqa: BLE001
        return {
            "status": "error",
            "error": str(exc),
            "session_id": None,
        }


# =============================================================================
# 2. act - Execute browser actions via natural language
# =============================================================================


@mcp.tool()
async def act(
    session_id: str,
    prompt: str,
    max_steps: int | None = None,
    auto_screenshot: bool = False,
) -> dict[str, Any]:
    """Execute browser actions via natural language in an existing session.

    PROMPTING TIPS:
    - State one clear objective per call instead of combining many goals
    - Describe the expected observable outcome on the page
    - Keep instructions concrete and page-specific
    - Use absolute dates and explicit field values

    STOP CONDITIONS (include when approaching sensitive flows):
    - "stop if a login form appears"
    - "stop before entering payment information"
    - "stop if a CAPTCHA or verification challenge appears"

    STEP BUDGET:
    - Nova Act is most reliable when tasks stay under about 30 steps
    - Break larger workflows into multiple act() calls
    """
    runtime = await session_manager.get_session(session_id)
    return await invoke_act(
        runtime=runtime,
        mode="act",
        prompt=prompt,
        max_steps=max_steps,
        auto_screenshot=auto_screenshot,
    )


# =============================================================================
# 3. act_get - Execute + extract with format=text|json
# =============================================================================


@mcp.tool()
async def act_get(
    session_id: str,
    prompt: str,
    format: str = "text",
    schema: Any | None = None,
    max_steps: int | None = None,
    auto_screenshot: bool = False,
) -> dict[str, Any]:
    """Extract data or verify page state from the current page via natural language.

    FORMAT SELECTION:
    - format="text" (default): For summaries, verification, and simple checks
    - format="json" + schema: For structured data needed by downstream code

    EXTRACTION GUIDANCE:
    - Put extraction in its own call, separate from navigation
    - Use act_get() for verification and state checks after act()
    - Be explicit about which facts or fields must be returned
    """
    output_format = (format or "text").strip().lower()
    if output_format not in {"text", "json"}:
        return {
            "status": "error",
            "session_id": session_id,
            "errors": ["Unsupported format. Use one of: text, json"],
        }

    runtime = await session_manager.get_session(session_id)
    effective_schema = schema
    if output_format == "json" and effective_schema is None:
        effective_schema = {"type": "object"}

    return await invoke_act(
        runtime=runtime,
        mode="act_get",
        prompt=prompt,
        max_steps=max_steps,
        schema=effective_schema,
        auto_screenshot=auto_screenshot,
        output_format=output_format,
    )


# =============================================================================
# 4. go_to_url - Navigate directly to URL without LLM call
# =============================================================================


@mcp.tool()
async def go_to_url(session_id: str, url: str) -> dict[str, Any]:
    """Navigate directly to a URL without using an LLM call.

    Use this when you already know the exact destination URL.
    Faster and more reliable than asking act() to navigate naturally.
    """
    runtime = await session_manager.get_session(session_id)
    final_url = await navigate_to_url(runtime, url)
    return {
        "session_id": session_id,
        "url": url,
        "status": "ok",
        "final_url": final_url,
    }


# =============================================================================
# 5. get_page_content - Return current page content as text or html
# =============================================================================


@mcp.tool()
async def get_page_content(session_id: str, format: str = "text") -> dict[str, Any]:
    """Get raw page content from an active session.

    FORMAT OPTIONS:
    - text (default): Visible text only
    - html: Full DOM including tags

    Use act_get() when you want Nova Act to interpret the page or return specific fields.
    """
    runtime = await session_manager.get_session(session_id)
    requested_format = (format or "text").strip().lower()
    if requested_format not in {"text", "html"}:
        return {
            "status": "error",
            "session_id": session_id,
            "format": requested_format,
            "errors": ["Unsupported format. Use one of: text, html"],
        }

    runtime.touch()
    state = get_state()
    try:
        if requested_format == "html":
            raw_content = await get_page_html(runtime)
            file_ext = "html"
        else:
            raw_content = await get_page_text(runtime)
            file_ext = "txt"

        # Truncate if needed, save full content to session artifact dir
        truncation = truncate_content(
            content=raw_content,
            max_chars=state.max_content_chars,
            save_path=runtime.artifact_dir / f"page_content.{file_ext}" if len(raw_content) > state.max_content_chars else None,
        )

        return {
            "status": "ok",
            "session_id": session_id,
            "format": requested_format,
            "final_url": get_current_url(runtime.nova),
            "content": truncation["content"],
            "content_truncated": truncation["truncated"],
            "full_content_path": truncation["full_content_path"],
            "content_length": truncation["content_length"],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "error",
            "session_id": session_id,
            "format": requested_format,
            "final_url": get_current_url(runtime.nova),
            "errors": [str(exc)],
        }


# =============================================================================
# 6. screenshot - Capture screenshot to local path
# =============================================================================


@mcp.tool()
async def screenshot(session_id: str, destination: str | None = None) -> dict[str, Any]:
    """Capture a screenshot of the current page.

    DESTINATION OPTIONS:
    - Omit: Saves to session artifact directory
    - Local path: Saves to specified path

    Returns local_path in response.
    """
    runtime = await session_manager.get_session(session_id)
    runtime.touch()

    async with runtime.lock:
        runtime.touch()
        screenshot_id = str(uuid.uuid4())

        if destination:
            local_path = Path(destination).expanduser()
        else:
            local_path = runtime.artifact_dir / f"{screenshot_id}.png"

        local_path.parent.mkdir(parents=True, exist_ok=True)
        captured_path = await capture_screenshot(runtime.nova, local_path)
        if captured_path is None:
            return {
                "status": "error",
                "session_id": session_id,
                "errors": ["Failed to capture screenshot"],
                "local_path": None,
            }

        return {
            "status": "ok",
            "session_id": session_id,
            "local_path": captured_path,
            "destination": destination,
        }


# =============================================================================
# 7. session_close - Terminate browser and cleanup
# =============================================================================


@mcp.tool()
async def session_close(session_id: str) -> dict[str, Any]:
    """Close a session and terminate its browser.

    Call this when done with a browsing session to free resources.
    Sessions also auto-close after 30 minutes of inactivity.
    """
    closed = await session_manager.close_session(session_id)
    return {"session_id": session_id, "closed": closed}


# =============================================================================
# 8. session_list - List active sessions (debugging)
# =============================================================================


@mcp.tool()
async def session_list() -> dict[str, Any]:
    """List all active browser sessions.

    Useful for debugging and observability. Shows session state including
    idle time, browser backend, and current URL.
    """
    sessions = await session_manager.list_sessions()
    return {
        "status": "ok",
        "count": len(sessions),
        "sessions": sessions,
    }


# =============================================================================
# 9. Optional toolsets (registered via --toolsets CLI flag)
# =============================================================================


def register_toolsets() -> None:
    for name in get_state().active_toolsets:
        for tool_fn in get_toolset(name).tools:
            mcp.tool()(tool_fn)

"""Session management for Nova Act browser sessions."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError
from nova_act import Workflow
from nova_act.asyncio import NovaAct, SecurityOptions

from amazon_nova_act_mcp.modules import agentcore
from amazon_nova_act_mcp.modules.settings import (
    ARTIFACT_ROOT,
    DEFAULT_BROWSER_BACKEND,
    DEFAULT_CHROME_USER_DATA_DIR,
    IDLE_TTL_SECONDS,
    SWEEP_INTERVAL_SECONDS,
    get_s3_export_bucket,
)
from amazon_nova_act_mcp.modules.state import AuthMode, get_state

LOGGER = logging.getLogger(__name__)


# =============================================================================
# Async SDK helpers
# =============================================================================


async def _nova_start(nova: NovaAct) -> None:
    """Start Nova session."""
    await nova.start()


async def _nova_stop(nova: NovaAct) -> None:
    """Stop Nova session."""
    await nova.stop()


async def _nova_go_to_url(nova: NovaAct, url: str) -> None:
    """Navigate to URL."""
    await nova.go_to_url(url)


async def _nova_act(nova: NovaAct, prompt: str, **kwargs: Any) -> Any:
    """Execute act."""
    return await nova.act(prompt, **kwargs)


async def _nova_act_get(nova: NovaAct, prompt: str, **kwargs: Any) -> Any:
    """Execute act_get."""
    return await nova.act_get(prompt, **kwargs)


async def _page_screenshot(page: Any, path: str, full_page: bool = True) -> None:
    """Take page screenshot."""
    await page.screenshot(path=path, full_page=full_page)


async def _page_content(page: Any) -> str:
    """Get page HTML content."""
    return await page.content()


async def _page_evaluate(page: Any, script: str) -> Any:
    """Evaluate JS on page."""
    return await page.evaluate(script)


# =============================================================================
# Workflow helpers (IAM auth only)
# =============================================================================


def _ensure_workflow_definition(
    workflow_definition_name: str,
    aws_region: str,
    aws_profile: str | None = None,
) -> tuple[str | None, bool]:
    """Ensure a Nova Act workflow definition exists, creating if needed.

    Returns:
        Tuple of (workflow_arn, was_created)
    """
    session = boto3.Session(region_name=aws_region, profile_name=aws_profile)
    client = session.client("nova-act")
    try:
        got = client.get_workflow_definition(workflowDefinitionName=workflow_definition_name)
        arn = got.get("arn")
        return arn, False
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code not in {"ResourceNotFoundException", "404", "NotFound"}:
            raise

    create_kwargs: dict[str, Any] = {
        "name": workflow_definition_name,
    }
    s3_bucket = get_s3_export_bucket()
    if s3_bucket:
        create_kwargs["exportConfig"] = {"s3BucketName": s3_bucket}
    created = client.create_workflow_definition(**create_kwargs)
    return created.get("arn"), True


# =============================================================================
# AgentCore backend setup
# =============================================================================


def _setup_agentcore_backend(
    *,
    agentcore_config: agentcore.AgentCoreBrowserConfig,
    session_id: str,
    aws_profile: str | None,
) -> tuple[dict[str, Any], str, dict[str, str]]:
    """Set up AgentCore browser backend.

    Returns:
        Tuple of (backend_details, cdp_endpoint_url, cdp_headers)
    """
    resolved_region = agentcore_config.region_name
    resolved_browser_name = agentcore_config.browser_name
    resolved_network_mode = agentcore_config.network_mode.strip().upper()
    if resolved_network_mode != "PUBLIC":
        raise ValueError("agentcore_network_mode must be PUBLIC")

    (
        resolved_browser_id,
        browser_created,
    ) = agentcore.ensure_browser_definition(
        region_name=resolved_region,
        browser_name=resolved_browser_name,
        browser_id=agentcore_config.browser_id,
        execution_role_arn=agentcore_config.execution_role_arn,
        enable_web_bot_auth=agentcore_config.enable_web_bot_auth,
        network_mode=resolved_network_mode,
        aws_profile=aws_profile,
    )

    (
        agentcore_session_id,
        cdp_endpoint_url,
        cdp_headers,
    ) = agentcore.start_browser_session(
        region_name=resolved_region,
        browser_id=resolved_browser_id,
        session_timeout_seconds=agentcore_config.session_timeout_seconds,
        session_name=f"nova-act-mcp-{session_id[:8]}",
    )

    backend_details = {
        "agentcore_region": resolved_region,
        "agentcore_browser_id": resolved_browser_id,
        "agentcore_browser_name": resolved_browser_name,
        "agentcore_browser_created": browser_created,
        "agentcore_session_id": agentcore_session_id,
        "agentcore_enable_web_bot_auth": agentcore_config.enable_web_bot_auth,
        "agentcore_network_mode": resolved_network_mode,
        "agentcore_session_timeout_seconds": agentcore_config.session_timeout_seconds,
    }

    return backend_details, cdp_endpoint_url, cdp_headers


# =============================================================================
# NovaAct kwargs builder
# =============================================================================


def _build_nova_kwargs(
    *,
    resolved_backend: str,
    headless: bool,
    ignore_https_errors: bool,
    go_to_url_timeout_s: int,
    user_agent: str | None,
    record_video: bool,
    logs_directory: str | None,
    use_default_chrome_browser: bool,
    user_data_dir: str | None,
    clone_user_data_dir: bool | None,
    allowed_file_upload_paths: list[str] | None,
    use_api_key: bool,
    api_key: str | None,
    entered_workflow: Any,
    cdp_endpoint_url: str | None = None,
    cdp_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build kwargs dict for the NovaAct constructor.

    Pure function — no I/O, no side effects.
    """
    initial_page = "about:blank"

    if resolved_backend == "agentcore":
        nova_kwargs: dict[str, Any] = {
            "starting_page": initial_page,
            "ignore_https_errors": ignore_https_errors,
            "go_to_url_timeout": go_to_url_timeout_s,
            "user_agent": user_agent,
            "cdp_endpoint_url": cdp_endpoint_url,
            "cdp_headers": cdp_headers,
        }
    else:
        nova_kwargs = {
            "starting_page": initial_page,
            "headless": headless,
            "ignore_https_errors": ignore_https_errors,
            "go_to_url_timeout": go_to_url_timeout_s,
            "user_agent": user_agent,
            "record_video": record_video,
        }

    if logs_directory is not None:
        nova_kwargs["logs_directory"] = logs_directory

    if resolved_backend == "local":
        if use_default_chrome_browser:
            nova_kwargs["use_default_chrome_browser"] = True
            nova_kwargs["clone_user_data_dir"] = False
            resolved_user_data_dir = user_data_dir or str(DEFAULT_CHROME_USER_DATA_DIR)
            nova_kwargs["user_data_dir"] = resolved_user_data_dir
        elif user_data_dir is not None:
            nova_kwargs["user_data_dir"] = user_data_dir
            if clone_user_data_dir is not None:
                nova_kwargs["clone_user_data_dir"] = clone_user_data_dir

    if allowed_file_upload_paths is not None:
        nova_kwargs["security_options"] = SecurityOptions(
            allowed_file_upload_paths=allowed_file_upload_paths
        )

    if use_api_key:
        nova_kwargs["nova_act_api_key"] = api_key
    else:
        nova_kwargs["workflow"] = entered_workflow

    return nova_kwargs


# =============================================================================
# SessionRuntime - State for an active session
# =============================================================================


@dataclass
class SessionRuntime:
    """Runtime state for an active browser session."""

    session_id: str
    nova: NovaAct
    workflow: Workflow | None
    auth_mode: AuthMode
    artifact_dir: Path
    browser_backend: str = DEFAULT_BROWSER_BACKEND
    backend_details: dict[str, Any] = field(default_factory=dict)
    created_at_epoch: float = field(default_factory=time.time)
    last_active_epoch: float = field(default_factory=time.time)
    has_invoked_act: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def touch(self) -> None:
        """Update last active timestamp."""
        self.last_active_epoch = time.time()

    @property
    def created_at_iso(self) -> str:
        """Return creation time as ISO format string."""
        return datetime.fromtimestamp(self.created_at_epoch, tz=UTC).isoformat()


# =============================================================================
# SessionManager - Session lifecycle management
# =============================================================================


class SessionManager:
    """Manages browser session lifecycle."""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionRuntime] = {}
        self._sessions_lock = asyncio.Lock()
        self._sweeper_task: asyncio.Task[None] | None = None

    async def ensure_sweeper(self) -> None:
        """Ensure the idle session sweeper is running."""
        if self._sweeper_task and not self._sweeper_task.done():
            return
        self._sweeper_task = asyncio.create_task(self._sweep_idle_sessions())

    async def create_session(
        self,
        starting_page_url: str | None = None,
        headless: bool = True,
        ignore_https_errors: bool = True,
        go_to_url_timeout_s: int = 120,
        start_page_retries: int = 2,
        user_agent: str | None = None,
        allowed_file_upload_paths: list[str] | None = None,
        use_default_chrome_browser: bool = False,
        user_data_dir: str | None = None,
        clone_user_data_dir: bool | None = None,
        logs_directory: str | None = None,
        record_video: bool = False,
        browser_backend: str = DEFAULT_BROWSER_BACKEND,
        agentcore_config: agentcore.AgentCoreBrowserConfig | None = None,
    ) -> SessionRuntime:
        """Create a new browser session.

        Server-level config (auth, region, model, etc.) is read from get_state().
        Only per-session params are passed as arguments.
        """
        state = get_state()
        session_id = str(uuid.uuid4())
        artifact_dir = ARTIFACT_ROOT / session_id
        artifact_dir.mkdir(parents=True, exist_ok=True)

        resolved_backend = (browser_backend or DEFAULT_BROWSER_BACKEND).strip().lower()
        if resolved_backend not in {"local", "agentcore"}:
            raise ValueError("Unsupported browser_backend. Use one of: local, agentcore")
        if resolved_backend == "agentcore":
            if use_default_chrome_browser or user_data_dir is not None or clone_user_data_dir is not None:
                raise ValueError(
                    "use_default_chrome_browser/user_data_dir/clone_user_data_dir are not supported for agentcore backend"
                )
            if agentcore_config is None:
                raise ValueError("agentcore_config is required when browser_backend=agentcore")
            if (
                agentcore_config.session_timeout_seconds < 60
                or agentcore_config.session_timeout_seconds > 43200
            ):
                raise ValueError("agentcore_session_timeout_seconds must be between 60 and 43200")

        # Auth from server state (computed once at startup)
        LOGGER.info(
            "Session auth: mode=%s, aws_region=%s, aws_profile=%s, aws_available=%s",
            state.auth_mode.value,
            state.aws_region,
            state.aws_profile,
            state.aws_available,
        )

        use_api_key = state.auth_mode == AuthMode.API_KEY
        boto_session_kwargs: dict[str, Any] = {
            "region_name": state.aws_region,
            "profile_name": state.aws_profile,
        }

        workflow: Workflow | None = None
        if not use_api_key:
            # IAM mode: ensure workflow definition exists
            _ensure_workflow_definition(
                workflow_definition_name=state.workflow_definition_name,
                aws_region=state.aws_region,
                aws_profile=state.aws_profile,
            )

            workflow = Workflow(
                model_id=state.model_id,
                workflow_definition_name=state.workflow_definition_name,
                boto_session_kwargs=boto_session_kwargs,  # type: ignore[arg-type]
            )

        entered_workflow: Workflow | None = None
        nova: NovaAct | None = None
        backend_details: dict[str, Any] = {}
        cdp_endpoint_url: str | None = None
        cdp_headers: dict[str, str] | None = None

        try:
            if workflow is not None:
                entered_workflow = workflow.__enter__()

            if resolved_backend == "agentcore":
                assert agentcore_config is not None
                backend_details, cdp_endpoint_url, cdp_headers = _setup_agentcore_backend(
                    agentcore_config=agentcore_config,
                    session_id=session_id,
                    aws_profile=state.aws_profile,
                )

            nova_kwargs = _build_nova_kwargs(
                resolved_backend=resolved_backend,
                headless=headless,
                ignore_https_errors=ignore_https_errors,
                go_to_url_timeout_s=go_to_url_timeout_s,
                user_agent=user_agent,
                record_video=record_video,
                logs_directory=logs_directory,
                use_default_chrome_browser=use_default_chrome_browser,
                user_data_dir=user_data_dir,
                clone_user_data_dir=clone_user_data_dir,
                allowed_file_upload_paths=allowed_file_upload_paths,
                use_api_key=use_api_key,
                api_key=state.api_key,
                entered_workflow=entered_workflow,
                cdp_endpoint_url=cdp_endpoint_url,
                cdp_headers=cdp_headers,
            )

            nova = NovaAct(**nova_kwargs)
            await _nova_start(nova)

            if starting_page_url:
                await self._navigate_with_retries(nova, starting_page_url, retries=start_page_retries)

        except Exception:
            if nova is not None:
                await shutdown_nova(nova)
            await agentcore.shutdown_for_backend_details(backend_details)
            await shutdown_workflow(entered_workflow or workflow)
            raise

        runtime = SessionRuntime(
            session_id=session_id,
            nova=nova,
            workflow=entered_workflow or workflow,
            auth_mode=state.auth_mode,
            artifact_dir=artifact_dir,
            browser_backend=resolved_backend,
            backend_details=backend_details,
        )

        async with self._sessions_lock:
            self._sessions[session_id] = runtime

        return runtime

    async def _navigate_with_retries(self, nova: NovaAct, url: str, retries: int) -> None:
        """Navigate to URL with retry logic."""
        attempts = max(1, retries + 1)
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                await _nova_go_to_url(nova, url)
                return
            except Exception as exc:
                last_exc = exc
                if attempt >= attempts:
                    break
                LOGGER.warning("go_to_url failed (attempt %s/%s): %s", attempt, attempts, exc)
                await asyncio.sleep(2)
        raise last_exc  # type: ignore[misc]  # loop guarantees last_exc is set

    async def get_session(self, session_id: str) -> SessionRuntime:
        """Get a session by ID."""
        async with self._sessions_lock:
            runtime = self._sessions.get(session_id)
        if runtime is None:
            raise KeyError(f"Unknown session_id: {session_id}")
        return runtime

    async def close_session(self, session_id: str) -> bool:
        """Close a session and cleanup resources."""
        async with self._sessions_lock:
            runtime = self._sessions.pop(session_id, None)
        if runtime is None:
            return False
        await shutdown_nova(runtime.nova)
        await shutdown_agentcore_for_runtime(runtime)
        await shutdown_workflow(runtime.workflow)
        return True

    async def list_sessions(self) -> list[dict[str, Any]]:
        """List all active sessions."""
        sessions = []
        for session_id, runtime in self._sessions.items():
            idle_seconds = int(time.time() - runtime.last_active_epoch)
            sessions.append({
                "session_id": session_id,
                "created_at": runtime.created_at_iso,
                "idle_seconds": idle_seconds,
                "browser_backend": runtime.browser_backend,
                "auth_mode": runtime.auth_mode.value,
                "has_invoked_act": runtime.has_invoked_act,
                "current_url": get_current_url(runtime.nova),
            })
        return sessions

    async def _sweep_idle_sessions(self) -> None:
        """Background task to cleanup idle sessions."""
        while True:
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
            now = time.time()
            stale: list[str] = []
            async with self._sessions_lock:
                for session_id, runtime in self._sessions.items():
                    if now - runtime.last_active_epoch > IDLE_TTL_SECONDS:
                        stale.append(session_id)
                for session_id in stale:
                    runtime = self._sessions.pop(session_id)
                    asyncio.create_task(shutdown_session_runtime(runtime))
            if stale:
                LOGGER.info("Cleaned up %s idle sessions", len(stale))


# =============================================================================
# Helper functions
# =============================================================================


def truncate_content(
    content: str,
    max_chars: int,
    save_path: Path | None = None,
) -> dict[str, Any]:
    """Truncate content if it exceeds max_chars, optionally saving full content to file.

    Returns a dict with:
        - content: The (possibly truncated) content
        - truncated: Whether truncation occurred
        - full_content_path: Path to full content file (if truncated and save_path provided)
        - content_length: Original content length in chars
    """
    content_length = len(content)

    if content_length <= max_chars:
        return {
            "content": content,
            "truncated": False,
            "full_content_path": None,
            "content_length": content_length,
        }

    # Save full content to file if path provided
    full_content_path: str | None = None
    if save_path is not None:
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_text(content, encoding="utf-8")
        full_content_path = str(save_path)

    # Truncate with brief message (path is in full_content_path field)
    truncated_content = content[:max_chars] + f"\n\n[Truncated at {max_chars:,} of {content_length:,} chars]"

    return {
        "content": truncated_content,
        "truncated": True,
        "full_content_path": full_content_path,
        "content_length": content_length,
    }


def get_current_url(nova: NovaAct) -> str | None:
    """Get the current URL from a Nova instance."""
    for attr_name in ("current_url", "url"):
        value = getattr(nova, attr_name, None)
        if isinstance(value, str):
            return value
    page = getattr(nova, "page", None)
    if page is not None:
        url = getattr(page, "url", None)
        if isinstance(url, str):
            return url
    return None


async def navigate_to_url(runtime: SessionRuntime, url: str) -> str | None:
    """Navigate to a URL and return the final URL."""
    async with runtime.lock:
        await _nova_go_to_url(runtime.nova, url)
        runtime.touch()
        return get_current_url(runtime.nova)


async def get_page_text(runtime: SessionRuntime) -> str:
    """Get visible text content from the current page."""
    page = getattr(runtime.nova, "page", None)
    if page is None:
        raise RuntimeError("No active page available for session")
    result = await _page_evaluate(page, "() => document.body ? document.body.innerText : ''")
    return str(result) if not isinstance(result, str) else result


async def get_page_html(runtime: SessionRuntime) -> str:
    """Get full HTML content from the current page."""
    page = getattr(runtime.nova, "page", None)
    if page is None:
        raise RuntimeError("No active page available for session")
    result = await _page_content(page)
    return str(result) if not isinstance(result, str) else result


def get_recommendation_for_blocker(reason: str, browser_backend: str) -> str:
    """Get a recommendation message for a blocker type."""
    if browser_backend == "agentcore":
        return "This session is already using AgentCore. Stop and return the blocker instead of retrying on this page."
    if reason in {"access_denied", "cloudflare_challenge", "captcha_required"}:
        return "Close this session and use session_create_agentcore() for anti-bot bypass."
    return "Stop and return the blocker instead of continuing on this page."


async def shutdown_nova(nova: NovaAct) -> None:
    """Shutdown a NovaAct instance."""
    try:
        await _nova_stop(nova)
    except Exception:
        LOGGER.exception("Failed to stop NovaAct during shutdown")


async def shutdown_workflow(workflow: Workflow | None) -> None:
    """Shutdown a Workflow context."""
    if workflow is None:
        return
    try:
        await asyncio.to_thread(workflow.__exit__, None, None, None)
    except Exception:
        LOGGER.exception("Failed to close Workflow context")


async def shutdown_agentcore_for_runtime(runtime: SessionRuntime) -> None:
    """Shutdown AgentCore browser session if applicable."""
    if runtime.browser_backend != "agentcore":
        return
    await agentcore.shutdown_for_backend_details(runtime.backend_details)


async def shutdown_session_runtime(runtime: SessionRuntime) -> None:
    """Shutdown a session runtime completely."""
    try:
        await shutdown_nova(runtime.nova)
    finally:
        await shutdown_agentcore_for_runtime(runtime)
    await shutdown_workflow(runtime.workflow)


# =============================================================================
# Page health assessment
# =============================================================================


async def assess_page_health(nova: NovaAct, browser_backend: str) -> dict[str, Any]:
    """Assess if the current page is blocked or working."""
    schema = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["working", "blocked", "unclear"]},
            "reason": {"type": "string"},
            "evidence": {"type": "string"},
        },
        "required": ["status", "reason", "evidence"],
    }
    prompt = (
        "Classify the current page state for browser automation. Determine whether the page is: "
        '(1) "working" for the current task, '
        '(2) "blocked" by anti-bot detection, CAPTCHA, access restriction, or verification challenge, or '
        '(3) "unclear". '
        "Do not navigate, click, type, retry, or attempt recovery. "
        "Inspect only the current page and return JSON with keys status, reason, and evidence. "
        "Use a short lowercase reason such as access_denied, cloudflare_challenge, captcha_required, auth_required, or unclear."
    )

    try:
        raw = await _nova_act_get(nova, prompt, schema=schema, max_steps=3)
    except Exception:
        LOGGER.debug("Nova Act page health assessment failed", exc_info=True)
        return {
            "status": "unknown",
            "reason": None,
            "recommendation": None,
            "final_url": get_current_url(nova),
        }

    parsed = getattr(raw, "parsed_response", None)
    response = getattr(raw, "response", None)
    data = parsed
    if data is None and isinstance(response, str):
        try:
            data = json.loads(response)
        except json.JSONDecodeError:
            data = None
    if not isinstance(data, dict):
        return {
            "status": "unknown",
            "reason": None,
            "recommendation": None,
            "final_url": get_current_url(nova),
        }

    status = str(data.get("status", "unclear")).strip().lower()
    reason = data.get("reason")
    evidence = data.get("evidence")
    normalized_reason = str(reason).strip().lower() if isinstance(reason, str) and reason.strip() else None

    if status == "blocked":
        return {
            "status": "blocked",
            "reason": normalized_reason or "blocked",
            "recommendation": get_recommendation_for_blocker(normalized_reason or "blocked", browser_backend),
            "evidence": evidence if isinstance(evidence, str) else None,
            "final_url": get_current_url(nova),
        }
    if status == "working":
        return {
            "status": "ok",
            "reason": normalized_reason,
            "recommendation": None,
            "evidence": evidence if isinstance(evidence, str) else None,
            "final_url": get_current_url(nova),
        }
    return {
        "status": "unclear",
        "reason": normalized_reason or "unclear",
        "recommendation": None,
        "evidence": evidence if isinstance(evidence, str) else None,
        "final_url": get_current_url(nova),
    }


# =============================================================================
# Screenshot capture
# =============================================================================


async def capture_screenshot(nova: NovaAct, out_path: Path) -> str | None:
    """Capture a screenshot from the current page."""
    out_path.parent.mkdir(parents=True, exist_ok=True)

    page = getattr(nova, "page", None)
    if page is not None:
        try:
            await _page_screenshot(page, str(out_path), full_page=True)
            return str(out_path)
        except Exception:
            LOGGER.exception("page.screenshot failed")

    return None


# =============================================================================
# Action invocation
# =============================================================================


async def invoke_act(
    runtime: SessionRuntime,
    mode: str,
    prompt: str,
    max_steps: int | None,
    schema: Any = None,
    auto_screenshot: bool = False,
    output_format: str = "text",
) -> dict[str, Any]:
    """Execute an act or act_get command."""
    run_id = str(uuid.uuid4())
    screenshot_path = runtime.artifact_dir / f"{run_id}.png"
    runtime.touch()

    async with runtime.lock:
        runtime.touch()
        try:
            kwargs: dict[str, Any] = {}
            if max_steps is not None:
                if max_steps >= 100:
                    LOGGER.warning("max_steps=%d exceeds limit, clamping to 99", max_steps)
                kwargs["max_steps"] = min(max_steps, 99)

            if mode == "act":
                raw = await _nova_act(runtime.nova, prompt, **kwargs)
            elif mode == "act_get":
                if schema is not None:
                    raw = await _nova_act_get(runtime.nova, prompt, schema=schema, **kwargs)
                else:
                    raw = await _nova_act_get(runtime.nova, prompt, **kwargs)
            else:
                raise ValueError(f"Unsupported mode: {mode}")

            runtime.has_invoked_act = True

            screenshot: str | None = None
            if auto_screenshot:
                screenshot = await capture_screenshot(runtime.nova, screenshot_path)
            data: Any = raw
            summary = "Action completed"

            if mode == "act_get":
                response = getattr(raw, "response", None)
                parsed_response = getattr(raw, "parsed_response", None)
                if output_format == "json":
                    if parsed_response is not None:
                        data = parsed_response
                    elif isinstance(response, str):
                        try:
                            data = json.loads(response)
                        except json.JSONDecodeError:
                            data = {"response": response}
                    else:
                        data = {"response": response if response is not None else raw}
                else:
                    if response is None:
                        data = str(raw)
                    elif isinstance(response, str):
                        data = response
                    else:
                        data = str(response)
                summary = "Extraction completed"

            return {
                "status": "ok",
                "summary": summary,
                "final_url": get_current_url(runtime.nova),
                "data": data,
                "errors": [],
                "screenshot_path": screenshot,
                "run_id": run_id,
                "session_id": runtime.session_id,
            }
        except Exception as exc:
            screenshot = None
            if auto_screenshot:
                screenshot = await capture_screenshot(runtime.nova, screenshot_path)
            page_health = await assess_page_health(runtime.nova, runtime.browser_backend)
            if page_health["status"] == "blocked":
                return {
                    "status": "error",
                    "summary": "Page is blocked",
                    "blocker_type": page_health["reason"],
                    "recommendation": page_health["recommendation"],
                    "final_url": get_current_url(runtime.nova),
                    "data": None,
                    "errors": [str(exc)],
                    "screenshot_path": screenshot,
                    "run_id": run_id,
                    "session_id": runtime.session_id,
                    "page_health": page_health,
                }
            return {
                "status": "error",
                "summary": "Invocation failed",
                "final_url": get_current_url(runtime.nova),
                "data": None,
                "errors": [str(exc)],
                "screenshot_path": screenshot,
                "run_id": run_id,
                "session_id": runtime.session_id,
                "page_health": page_health if page_health["status"] != "unknown" else None,
            }
        finally:
            runtime.touch()


# =============================================================================
# Singleton instance
# =============================================================================

session_manager = SessionManager()

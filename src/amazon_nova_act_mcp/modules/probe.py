"""URL probing functionality for lightweight page triage."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any

import httpx


class ProbeReason(str, Enum):
    """Probe result reason codes."""

    COMPLETE = "complete"  # No browser needed, content available
    CLOUDFLARE_CHALLENGE = "cloudflare_challenge"  # Cloudflare protection detected
    CAPTCHA_REQUIRED = "captcha_required"  # CAPTCHA challenge detected
    ACCESS_DENIED = "access_denied"  # 403 or similar access block
    AUTH_REQUIRED = "auth_required"  # Login/authentication needed
    JAVASCRIPT_REQUIRED = "javascript_required"  # Explicit "enable JavaScript" message
    SPA_DETECTED = "spa_detected"  # JavaScript rendering required (inferred from structure)
    RATE_LIMITED = "rate_limited"  # 429 rate limit hit
    UNKNOWN = "unknown"  # Unknown issue, try browser

PROBE_ARTIFACT_ROOT = Path("/tmp/nova-probe")
PROBE_CACHE_TTL = timedelta(minutes=15)

# Cache for probe results: url -> (cached_at, result)
_probe_cache: dict[str, tuple[datetime, dict[str, Any]]] = {}


# =============================================================================
# Cache management
# =============================================================================


def get_cached(url: str) -> dict[str, Any] | None:
    """Get cached probe result if still fresh."""
    if url in _probe_cache:
        cached_at, result = _probe_cache[url]
        if datetime.now(UTC) - cached_at < PROBE_CACHE_TTL:
            return result
        del _probe_cache[url]
    return None


def set_cached(url: str, result: dict[str, Any]) -> None:
    """Cache a probe result."""
    _probe_cache[url] = (datetime.now(UTC), result)


# =============================================================================
# Content extraction
# =============================================================================


def extract_text(html: str) -> str:
    """Extract visible text from HTML using simple regex (no external parser)."""
    # Remove script and style content
    text = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Remove HTML comments
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    # Remove HTML tags
    text = re.sub(r"<[^>]+>", " ", text)
    # Decode common HTML entities
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    text = text.replace("&quot;", '"').replace("&#39;", "'")
    # Normalize whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_title(html: str) -> str | None:
    """Extract page title from HTML."""
    match = re.search(r"<title[^>]*>([^<]+)</title>", html, re.IGNORECASE)
    return match.group(1).strip() if match else None


# =============================================================================
# Blocker detection
# =============================================================================


def detect_blockers(
    content: str, headers: dict[str, str], status_code: int, text_content: str
) -> dict[str, Any]:
    """Analyze response for bot detection, auth walls, and SPA indicators."""
    result: dict[str, Any] = {
        "bot_detection": None,
        "auth_required": False,
        "javascript_required": False,
        "spa_detected": False,
        "access_denied": False,
        "rate_limited": False,
    }

    content_lower = content.lower()

    # Cloudflare detection
    cloudflare_signals = [
        "checking your browser" in content_lower,
        "cf-browser-verification" in content_lower,
        "challenges.cloudflare.com" in content_lower,
        "just a moment" in content_lower and "cloudflare" in content_lower,
        headers.get("server", "").lower() == "cloudflare" and status_code == 403,
        "cf-ray" in headers,
    ]
    if sum(cloudflare_signals) >= 2:
        result["bot_detection"] = "cloudflare"

    # CAPTCHA detection
    # Gate on content length: pages with substantial readable content likely have
    # optional CAPTCHAs (e.g., comment forms) rather than blocking CAPTCHAs
    captcha_signals = [
        "g-recaptcha" in content_lower,
        "hcaptcha" in content_lower,
        "recaptcha/api.js" in content_lower,
        "i'm not a robot" in content_lower,
        "verify you're human" in content_lower,
        "prove you are human" in content_lower,
    ]
    if any(captcha_signals) and result["bot_detection"] is None and len(text_content) < 1000:
        result["bot_detection"] = "captcha"

    # Auth wall detection
    # Strong signal: 401 status always indicates auth required
    if status_code == 401:
        result["auth_required"] = True

    # Keyword-based detection: only trigger if page has minimal content
    # Pages with substantial text (>1000 chars) aren't blocked by auth walls,
    # they just have login UI elements (e.g., ESPN.com with "Log In" in nav)
    if len(text_content) < 1000:
        auth_signals = [
            "sign in" in content_lower and ("required" in content_lower or "continue" in content_lower),
            "log in" in content_lower and ("required" in content_lower or "continue" in content_lower),
            "please login" in content_lower,
            "authentication required" in content_lower,
            'type="password"' in content_lower and 'type="email"' in content_lower,
        ]
        if any(auth_signals):
            result["auth_required"] = True

    # Access denied
    if status_code == 403 and result["bot_detection"] is None:
        if "access denied" in content_lower or "forbidden" in content_lower:
            result["access_denied"] = True

    # Rate limited
    if status_code == 429:
        result["rate_limited"] = True

    # Explicit JavaScript required message detection
    js_required_signals = [
        "javascript is disabled" in content_lower,
        "enable javascript" in content_lower,
        "javascript must be enabled" in content_lower,
        "requires javascript" in content_lower,
        "javascript is required" in content_lower,
        "you need to enable javascript" in content_lower,
        "please enable javascript" in content_lower,
    ]
    if any(js_required_signals):
        result["javascript_required"] = True

    # SPA detection: minimal text content but many script tags
    script_count = content_lower.count("<script")
    if len(text_content) < 200 and script_count > 3:
        result["spa_detected"] = True

    # Also detect common SPA frameworks with empty content
    spa_framework_signals = [
        'id="root"' in content_lower or 'id="app"' in content_lower,
        "__next_data__" in content_lower,
        "ng-app" in content_lower,
        "__vue__" in content_lower,
    ]
    if len(text_content) < 500 and any(spa_framework_signals):
        result["spa_detected"] = True

    return result


def determine_reason(detection: dict[str, Any]) -> tuple[ProbeReason, str, bool | None, list[str] | None]:
    """Determine the interactive reason and details from detection results.

    Returns:
        Tuple of (reason, reason_details, agentcore_available, agentcore_missing)
    """
    from amazon_nova_act_mcp.modules import agentcore

    agentcore_config_hint = (
        "AgentCore is the recommended fallback, but it is not configured on this server. "
        "Run `amazon-nova-act-mcp --configure-aws` to set up AgentCore."
    )

    # Check AgentCore availability for bot-detection related blockers
    agentcore_available: bool | None = None
    agentcore_missing: list[str] | None = None

    if detection.get("bot_detection") == "cloudflare":
        agentcore_available, agentcore_missing = agentcore.has_configuration()
        details = (
            "Cloudflare challenge detected."
            if agentcore_available
            else f"Cloudflare challenge detected. {agentcore_config_hint}"
        )
        return (ProbeReason.CLOUDFLARE_CHALLENGE, details, agentcore_available, agentcore_missing)

    if detection.get("bot_detection") == "captcha":
        agentcore_available, agentcore_missing = agentcore.has_configuration()
        details = (
            "CAPTCHA detected."
            if agentcore_available
            else f"CAPTCHA detected. {agentcore_config_hint}"
        )
        return (ProbeReason.CAPTCHA_REQUIRED, details, agentcore_available, agentcore_missing)

    if detection.get("auth_required"):
        return (
            ProbeReason.AUTH_REQUIRED,
            "Login/authentication required.",
            None,
            None,
        )

    if detection.get("access_denied"):
        agentcore_available, agentcore_missing = agentcore.has_configuration()
        details = (
            "Access denied (403)."
            if agentcore_available
            else f"Access denied (403). {agentcore_config_hint}"
        )
        return (ProbeReason.ACCESS_DENIED, details, agentcore_available, agentcore_missing)

    if detection.get("rate_limited"):
        return (
            ProbeReason.RATE_LIMITED,
            "Rate limited (429). Wait before retrying.",
            None,
            None,
        )

    if detection.get("javascript_required"):
        return (
            ProbeReason.JAVASCRIPT_REQUIRED,
            "Page requires JavaScript. Local browser will handle this.",
            None,
            None,
        )

    if detection.get("spa_detected"):
        return (
            ProbeReason.SPA_DETECTED,
            "JavaScript rendering required (SPA detected). Local browser will handle this.",
            None,
            None,
        )

    return (ProbeReason.UNKNOWN, "Could not determine specific reason.", None, None)


# =============================================================================
# Artifact saving
# =============================================================================


def save_artifacts(probe_id: str, html: str, text: str) -> dict[str, str]:
    """Save probe artifacts to disk."""
    artifact_dir = PROBE_ARTIFACT_ROOT / probe_id
    artifact_dir.mkdir(parents=True, exist_ok=True)

    html_path = artifact_dir / "page.html"
    text_path = artifact_dir / "content.txt"

    html_path.write_text(html, encoding="utf-8")
    text_path.write_text(text, encoding="utf-8")

    return {
        "html": str(html_path),
        "text": str(text_path),
    }


# =============================================================================
# Main probe implementation
# =============================================================================


async def probe_url_impl(
    url: str,
    intent: str,
    timeout_s: int = 30,
    verify_ssl: bool = True,
) -> dict[str, Any]:
    """Probe a URL via HTTP and analyze for blockers.

    Returns a dict with mode="complete" (content available) or mode="interactive" (browser needed).
    """
    # Check cache first
    cached = get_cached(url)
    if cached is not None:
        cached_copy = dict(cached)
        cached_copy["cached"] = True
        return cached_copy

    probe_id = str(uuid.uuid4())

    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=timeout_s,
            verify=verify_ssl,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
            },
        ) as client:
            response = await client.get(url)
    except httpx.TimeoutException:
        return {
            "status": "error",
            "mode": "error",
            "url": url,
            "errors": [f"Request timed out after {timeout_s} seconds"],
        }
    except httpx.RequestError as exc:
        return {
            "status": "error",
            "mode": "error",
            "url": url,
            "errors": [f"Request failed: {exc}"],
        }

    status_code = response.status_code
    headers = {k.lower(): v for k, v in response.headers.items()}
    content = response.text
    final_url = str(response.url)

    # Extract text and title
    text_content = extract_text(content)
    title = extract_title(content)

    # Detect blockers
    detection = detect_blockers(content, headers, status_code, text_content)

    # Save artifacts
    artifacts = save_artifacts(probe_id, content, text_content)

    # Determine if we can complete or need interactive mode
    needs_interactive = (
        detection["bot_detection"] is not None
        or detection["auth_required"]
        or detection["javascript_required"]
        or detection["access_denied"]
        or detection["rate_limited"]
        or detection["spa_detected"]
        or status_code >= 400
    )

    metadata = {
        "title": title,
        "content_type": headers.get("content-type", "unknown"),
        "content_size_kb": round(len(content) / 1024, 2),
        "text_length": len(text_content),
        "status_code": status_code,
    }

    if needs_interactive:
        reason, reason_details, agentcore_available, agentcore_missing = determine_reason(detection)
        result: dict[str, Any] = {
            "status": "ok",
            "mode": "interactive",
            "reason": reason.value,  # Use enum value for JSON serialization
            "reason_enum": reason,  # Keep enum for internal use
            "reason_details": reason_details,
            "url": url,
            "final_url": final_url,
            "metadata": metadata,
            "detection": detection,
            "artifacts": artifacts,
            "cached": False,
            "intent": intent,
        }
        if agentcore_available is not None:
            result["agentcore_available"] = agentcore_available
            result["agentcore_missing"] = agentcore_missing or []
    else:
        result = {
            "status": "ok",
            "mode": "complete",
            "reason_enum": ProbeReason.COMPLETE,  # For consistency
            "answer": text_content,
            "url": url,
            "final_url": final_url,
            "metadata": metadata,
            "artifacts": artifacts,
            "cached": False,
            "intent": intent,
        }

    # Cache the result
    set_cached(url, result)

    return result

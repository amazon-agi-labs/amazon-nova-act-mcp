"""UI design verification tools for the Nova Act MCP server.

Adds UI design verification and direct browser interaction capabilities
on top of the existing Nova Act MCP tool surface. All tools operate on
an active browser session via `runtime.nova.page` (Playwright).

Tool groups:
    Browser interaction (6) — deterministic Playwright actions, no model call
    JavaScript execution (1) — arbitrary JS in page context
    Design verification (5) — constraint-based CSS checks per category

Artifacts are written to a `.ui-verification/sessions/{session_id}/` directory.
The path is provided by the agent via `output_dir`, or defaults to a session-scoped temp folder.
"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from amazon_nova_act_mcp.modules.session import session_manager

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

STATUS_OK = "ok"
STATUS_ERROR = "error"

SCROLL_DISTANCE_PX = 500

ARTIFACT_DIR_NAME = ".ui-verification"

# Session-scoped temp directories for merge behavior when output_dir is not provided
_session_temp_dirs: dict[str, str] = {}


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class VerificationRule(BaseModel):
    """A single CSS verification rule."""
    name: str
    selector: str
    property: str
    constraint: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _get_page(session_id: str):
    """Resolve session and return (runtime, page). Raises on failure."""
    runtime = await session_manager.get_session(session_id)
    runtime.touch()
    page = getattr(runtime.nova, "page", None)
    if page is None:
        raise RuntimeError("No active page in session")
    return runtime, page


def _artifact_path(output_dir: str, session_id: str, category: str) -> Path:
    """Resolve artifact file path: {output_dir}/.ui-verification/sessions/{session_id}/{category}_assertions.json"""
    return Path(output_dir) / ARTIFACT_DIR_NAME / "sessions" / session_id / f"{category}_assertions.json"


def _load_existing_assertions(path: Path) -> dict[str, dict]:
    """Load existing assertions keyed by name, or empty dict if file missing."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    return {a["name"]: a for a in data.get("assertions", [])}


def _build_verification_js(rules: list[dict]) -> str:
    """Build the JavaScript that runs constraint checks in the browser.

    The generated JS is wrapped in a try-catch so browser errors
    don't propagate as unhandled exceptions.
    """
    checks = json.dumps([
        {"name": r["name"], "selector": r["selector"],
         "property": r["property"], "constraint": r["constraint"]}
        for r in rules
    ])
    return f"""(() => {{
try {{
{_CONSTRAINT_ENGINE_JS}
const checks = {checks};
const results = [];
for (const c of checks) {{
    const els = document.querySelectorAll(c.selector);
    if (els.length === 0) {{
        results.push({{name: c.name, passed: false, total: 0, passed_count: 0,
            failed_count: 0, failures: [{{reason: "selector not found: " + c.selector}}]}});
        continue;
    }}
    let passed_count = 0, failures = [];
    for (const el of els) {{
        const val = getComputedStyle(el).getPropertyValue(c.property);
        const r = matchConstraint(val, c.constraint);
        if (r.pass) passed_count++;
        else failures.push({{actual: r.reason,
            element: el.tagName + (el.getAttribute('class') ? "." + el.getAttribute('class').split(" ")[0] : "")}});
    }}
    results.push({{name: c.name, passed: failures.length === 0, total: els.length,
        passed_count, failed_count: failures.length, failures: failures.slice(0, 5)}});
}}
return results;
}} catch (e) {{
    return [{{name: "__error__", passed: false, total: 0, passed_count: 0, failed_count: 0,
        failures: [{{reason: "JS error: " + e.message}}]}}];
}}
}})()"""


# ---------------------------------------------------------------------------
# Browser interaction tools
# ---------------------------------------------------------------------------


async def navigate(session_id: str, url: str) -> dict[str, Any]:
    """Navigate to a URL. Use to move between pages during multi-page verification.

    Input: url — the URL to navigate to.
    Output: {url} — the new page URL after navigation.
    """
    runtime, page = await _get_page(session_id)
    async with runtime.lock:
        await page.goto(url)
        return {"status": STATUS_OK, "url": await page.evaluate("window.location.href")}


async def click(session_id: str, selector: str) -> dict[str, Any]:
    """Click an element by CSS selector. Use for navigation links, tabs, etc.

    Input: selector — CSS selector of the element to click.
    Output: {url, clicked} — the new page URL and the selector that was clicked.
    """
    runtime, page = await _get_page(session_id)
    async with runtime.lock:
        await page.click(selector)
        return {"status": STATUS_OK, "url": await page.evaluate("window.location.href"), "clicked": selector}


async def scroll(session_id: str, direction: Literal["up", "down"], selector: str | None = None) -> dict[str, Any]:
    """Scroll the page or a container up or down.

    Input:
      direction — "up" or "down"
      selector (optional) — CSS selector of a scrollable container. If omitted, scrolls the window.
    Output: {scrolled} — the direction scrolled.
    """
    runtime, page = await _get_page(session_id)
    px = SCROLL_DISTANCE_PX if direction == "down" else -SCROLL_DISTANCE_PX
    async with runtime.lock:
        if selector:
            await page.evaluate("([sel, px]) => document.querySelector(sel).scrollBy(0, px)", [selector, px])
        else:
            await page.evaluate("(px) => window.scrollBy(0, px)", px)
        return {"status": STATUS_OK, "scrolled": direction}


async def hover(session_id: str, selector: str) -> dict[str, Any]:
    """Hover over an element to reveal tooltips or dropdowns.

    Input: selector — CSS selector of the element to hover.
    """
    runtime, page = await _get_page(session_id)
    async with runtime.lock:
        await page.hover(selector)
        return {"status": STATUS_OK, "hovered": selector}


async def press_key(session_id: str, key: str) -> dict[str, Any]:
    """Press a keyboard key (Enter, Escape, Tab, ArrowDown, etc.).

    Input: key — the key name to press.
    """
    runtime, page = await _get_page(session_id)
    async with runtime.lock:
        await page.keyboard.press(key)
        return {"status": STATUS_OK, "key": key}


async def type_text(session_id: str, selector: str, text: str, clear_first: bool = True) -> dict[str, Any]:
    """Type text into an input element.

    Input:
      selector — CSS selector of the input element.
      text — the text to type.
      clear_first — if True (default), clears the field before typing.
    """
    runtime, page = await _get_page(session_id)
    async with runtime.lock:
        if clear_first:
            await page.fill(selector, text)
        else:
            await page.type(selector, text)
        return {"status": STATUS_OK, "selector": selector, "typed": text}


# ---------------------------------------------------------------------------
# JavaScript execution
# ---------------------------------------------------------------------------


async def evaluate_js(session_id: str, script: str) -> dict[str, Any]:
    """Run arbitrary JavaScript in the page context. Use for checks that the verify_* tools
    cannot express (element counting, cross-element relationships, contrast ratios, structural checks).

    Input: script — JavaScript string to evaluate.
    """
    runtime, page = await _get_page(session_id)
    async with runtime.lock:
        result = await page.evaluate(script)
        return {"status": STATUS_OK, "result": result}


# ---------------------------------------------------------------------------
# Design verification tools
# ---------------------------------------------------------------------------


async def _run_verify(session_id: str, rules: str, category: str, output_dir: str | None) -> dict[str, Any]:
    """Shared implementation for all verify_* tools.

    Flow:
    1. Parse the rules JSON from the agent
    2. Build JavaScript that runs the constraint engine in the browser
    3. Execute the JS via page.evaluate() — returns pass/fail per rule
    4. Determine artifact output path (agent-provided or temp folder)
    5. Load any existing assertions from a previous run (merge mode)
    6. Merge new results into existing assertions by name
    7. Write the merged artifact to disk
    8. Return summary (total, passed, failed, artifact_path)
    """
    runtime, page = await _get_page(session_id)

    # 1. Parse input rules
    try:
        rule_list = json.loads(rules) if isinstance(rules, str) else rules
    except json.JSONDecodeError as e:
        return {"status": STATUS_ERROR, "error": f"Invalid JSON in rules: {e}"}
    if not rule_list:
        return {"status": STATUS_ERROR, "error": "No rules provided"}

    # Validate required fields
    required_fields = {"name", "selector", "property", "constraint"}
    for r in rule_list:
        missing = required_fields - set(r.keys())
        if missing:
            return {"status": STATUS_ERROR, "error": f"Rule '{r.get('name', '?')}' missing fields: {missing}"}

    # 2-3. Build and execute constraint checks in the browser
    js = _build_verification_js(rule_list)
    async with runtime.lock:
        raw_results = await page.evaluate(js)
        url = await page.evaluate("window.location.href")

    # Check for JS-level errors caught by try-catch
    if raw_results and raw_results[0].get("name") == "__error__":
        return {"status": STATUS_ERROR, "error": raw_results[0]["failures"][0]["reason"]}

    # 4. Determine output path — reuse session-scoped temp dir for merge to work
    if output_dir:
        effective_dir = output_dir
    else:
        if session_id not in _session_temp_dirs:
            _session_temp_dirs[session_id] = tempfile.mkdtemp(prefix="ui-verification-")
        effective_dir = _session_temp_dirs[session_id]

    # 5. Load existing assertions for merge (warm start)
    artifact_file = _artifact_path(effective_dir, session_id, category)
    artifact_file.parent.mkdir(parents=True, exist_ok=True)
    assertions = _load_existing_assertions(artifact_file)

    # 6. Merge new results into existing by name
    now = datetime.now(timezone.utc).isoformat()
    for result in raw_results:
        name = result["name"]
        rule: dict[str, Any] = next((r for r in rule_list if r["name"] == name), {})
        assertions[name] = {
            "name": name,
            "selector": rule.get("selector", ""),
            "property": rule.get("property", ""),
            "constraint": rule.get("constraint", ""),
            "passed": result["passed"],
            "total_elements": result["total"],
            "passed_elements": result["passed_count"],
            "failed_elements": result["failed_count"],
            "failures": result.get("failures", []),
            "verified_at": now,
        }

    # 7. Write artifact (preserve created_at from previous run)
    existing_created = None
    if artifact_file.exists():
        existing_created = json.loads(artifact_file.read_text()).get("created_at")

    artifact_file.write_text(json.dumps({
        "category": category,
        "url": url,
        "created_at": existing_created or now,
        "updated_at": now,
        "assertions": list(assertions.values()),
    }, indent=2))

    # 8. Return summary
    passed = sum(1 for r in raw_results if r["passed"])
    return {
        "status": STATUS_OK,
        "artifact_path": str(artifact_file),
        "total": len(raw_results),
        "passed": passed,
        "failed": len(raw_results) - passed,
        "timestamp": now,
    }


async def verify_visual_style(session_id: str, rules: str, output_dir: str | None = None) -> dict[str, Any]:
    """Verify visual style rules (colors, typography, spacing, radii, shadows) against the live DOM.

    Input:
      rules — JSON string: array of {name, selector, property, constraint}.
             The name field must be verbatim text from the design spec.
      output_dir (optional) — directory for artifact output. Defaults to a temp folder.
    Writes to: {output_dir}/.ui-verification/sessions/{session_id}/visual_style_assertions.json
    Output: {artifact_path, total, passed, failed, timestamp}
    """
    return await _run_verify(session_id, rules, "visual_style", output_dir)


async def verify_components(session_id: str, rules: str, output_dir: str | None = None) -> dict[str, Any]:
    """Verify component rules (correct component used, correct variant, correct props) against the live DOM.

    Input: Same format as verify_visual_style.
    Writes to: {output_dir}/.ui-verification/sessions/{session_id}/component_rules_assertions.json
    Output: {artifact_path, total, passed, failed, timestamp}
    """
    return await _run_verify(session_id, rules, "component_rules", output_dir)


async def verify_accessibility(session_id: str, rules: str, output_dir: str | None = None) -> dict[str, Any]:
    """Verify accessibility rules (aria attributes, roles, landmarks, contrast) against the live DOM.

    Input: Same format as verify_visual_style.
    Writes to: {output_dir}/.ui-verification/sessions/{session_id}/accessibility_assertions.json
    Output: {artifact_path, total, passed, failed, timestamp}
    """
    return await _run_verify(session_id, rules, "accessibility", output_dir)


async def verify_project_rules(session_id: str, rules: str, output_dir: str | None = None) -> dict[str, Any]:
    """Verify project-specific rules (token usage, conventions, layout) against the live DOM.

    Input: Same format as verify_visual_style.
    Writes to: {output_dir}/.ui-verification/sessions/{session_id}/project_rules_assertions.json
    Output: {artifact_path, total, passed, failed, timestamp}
    """
    return await _run_verify(session_id, rules, "project_rules", output_dir)


async def verify_platform_conventions(session_id: str, rules: str, output_dir: str | None = None) -> dict[str, Any]:
    """Verify platform conventions (navigation patterns, page structure, content patterns) against the live DOM.

    Input: Same format as verify_visual_style.
    Writes to: {output_dir}/.ui-verification/sessions/{session_id}/platform_conventions_assertions.json
    Output: {artifact_path, total, passed, failed, timestamp}
    """
    return await _run_verify(session_id, rules, "platform_conventions", output_dir)


# ---------------------------------------------------------------------------
# Constraint Engine (JavaScript injected into the browser page)
# ---------------------------------------------------------------------------

_CONSTRAINT_ENGINE_JS = """
function matchConstraint(actual, constraint) {
    if (!actual && actual !== 0) return {pass: false, reason: "no value"};
    const str = String(actual).trim();
    if (constraint.startsWith("=")) {
        return {pass: str === constraint.slice(1).trim(), reason: str};
    }
    if (constraint.startsWith("!=")) {
        return {pass: str !== constraint.slice(2).trim(), reason: str};
    }
    const numMatch = constraint.match(/^([><=]+)\\s*([\\d.]+)(px|rem|em|%)?$/);
    if (numMatch) {
        const op = numMatch[1], threshold = parseFloat(numMatch[2]);
        const val = parseFloat(str);
        if (isNaN(val)) return {pass: false, reason: "not a number: " + str};
        const ops = {">=": val >= threshold, "<=": val <= threshold,
                     ">": val > threshold, "<": val < threshold};
        return {pass: !!ops[op], reason: str};
    }
    if (constraint.startsWith("~rgb(")) {
        const expected = constraint.slice(1).match(/rgb\\((\\d+),\\s*(\\d+),\\s*(\\d+)\\)/);
        const actual_m = str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
        if (!expected || !actual_m) return {pass: false, reason: str};
        const tol = 10;
        const pass = [1,2,3].every(i =>
            Math.abs(parseInt(expected[i]) - parseInt(actual_m[i])) <= tol);
        return {pass, reason: str};
    }
    if (constraint.startsWith("contains:")) {
        return {pass: str.toLowerCase().includes(constraint.slice(9).trim().toLowerCase()), reason: str};
    }
    if (constraint.startsWith("!contains:")) {
        return {pass: !str.toLowerCase().includes(constraint.slice(10).trim().toLowerCase()), reason: str};
    }
    const rgb = str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
    if (rgb) {
        const [r, g, b] = [parseInt(rgb[1]), parseInt(rgb[2]), parseInt(rgb[3])];
        const avg = (r + g + b) / 3;
        const spectrums = {
            "red": r > 180 && g < 120 && b < 120,
            "red-spectrum": r > 180 && g < 120 && b < 120,
            "blue": b > 180 && r < 120 && g < 120,
            "blue-spectrum": b > 180 && r < 120 && g < 120,
            "green": g > 180 && r < 120 && b < 120,
            "green-spectrum": g > 180 && r < 120 && b < 120,
            "dark": avg < 80,
            "light": avg > 200,
            "white": r > 240 && g > 240 && b > 240,
        };
        if (constraint in spectrums) return {pass: spectrums[constraint], reason: str};
    }
    if (constraint === "transparent") {
        return {pass: str === "rgba(0, 0, 0, 0)" || str === "transparent", reason: str};
    }
    return {pass: str === constraint, reason: str};
}
"""

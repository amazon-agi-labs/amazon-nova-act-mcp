"""Interactive setup wizard for Nova Act MCP Server.

This module provides two setup flows:

SIMPLE SETUP (--configure):
  Fast onboarding for API key users.
  1. API key configuration
  2. Chrome profile sync (macOS, optional)
  3. MCP client configuration

ADVANCED AWS SETUP (--configure-aws):
  For users who want IAM auth, AgentCore, or cost control via their AWS account.
  1. AWS account validation (STS)
  2. Nova Act service validation
  3. AgentCore service validation
  4. AgentCore execution role setup (same account as caller)
  5. AgentCore preference
  6. S3 export bucket (optional)
  7. Chrome profile sync (macOS, optional)
  8. MCP client configuration

LOCAL BROWSER SETUP (--configure-local-browser):
  Standalone Chrome profile sync for authenticated sessions (macOS only).
  Use this to re-sync your profile after the initial setup.
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from collections.abc import Mapping
from typing import Any, Callable

# MCP client config paths
CLAUDE_CODE_CONFIG = Path.home() / ".claude.json"
KIRO_CONFIG_DIR = Path.home() / ".kiro" / "settings"
KIRO_CONFIG = KIRO_CONFIG_DIR / "mcp.json"
MCP_SERVER_NAME = "nova-act-mcp"
MCP_SERVER_COMMAND = "amazon-nova-act-mcp"


def _detect_install_method() -> str:
    """Detect how the server was installed based on the running executable.

    Returns:
        "uvx" if running from uv cache (uvx invocation)
        "local" if running from a .venv directory
        "pip" if installed via pip (global or user install)
    """
    exe = sys.executable

    # Ask uv where its directories live, check if we're running from one.
    # Covers both uvx (cache dir) and uv tool install (tool dir).
    # This is robust across platforms, uv versions, and custom dirs.
    uv_bin = shutil.which("uv")
    if uv_bin:
        try:
            for uv_cmd in ([uv_bin, "cache", "dir"], [uv_bin, "tool", "dir"]):
                result = subprocess.run(
                    uv_cmd,
                    capture_output=True, text=True, timeout=5,
                )
                if result.returncode == 0:
                    uv_dir = result.stdout.strip()
                    if uv_dir and exe.startswith(uv_dir):
                        return "uvx"
        except (OSError, subprocess.TimeoutExpired):
            pass

    # Local development uses .venv
    if ".venv" in exe:
        return "local"
    # Otherwise assume pip install
    return "pip"


def _is_interactive() -> bool:
    """Check if we're running in an interactive terminal."""
    return sys.stdin.isatty()


# Env var names and resolution helpers from the central settings module.
from amazon_nova_act_mcp.modules.settings import (
    ENV_AGENTCORE_EXECUTION_ROLE_ARN as ENV_AGENTCORE_ROLE_ARN,
    ENV_API_KEY,
    ENV_AWS_PROFILE,
    ENV_AWS_REGION,
    ENV_PREFER_AGENTCORE,
    ENV_S3_EXPORT_BUCKET,
    detect_aws_profile,
    detect_aws_region,
    get_agentcore_execution_role_arn,
    get_api_key,
    get_s3_export_bucket,
)
from amazon_nova_act_mcp.modules.local_browser import sync_chrome_profile


def _print_header(title: str) -> None:
    """Print a section header."""
    print()
    print("=" * 60)
    print(f"  {title}")
    print("=" * 60)
    print()


def _print_success(msg: str) -> None:
    """Print a success message."""
    print(f"[OK] {msg}")


def _print_error(msg: str) -> None:
    """Print an error message."""
    print(f"[ERROR] {msg}", file=sys.stderr)


def _print_info(msg: str) -> None:
    """Print an info message."""
    print(f"[INFO] {msg}")


def _run_with_progress(message: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a blocking step with progress output.

    Uses a simple spinner on interactive terminals and plain log output otherwise.
    """
    if not sys.stdout.isatty():
        _print_info(f"{message}...")
        return fn(*args, **kwargs)

    stop_event = threading.Event()
    frames = ["|", "/", "-", "\\"]

    def _spinner() -> None:
        idx = 0
        while not stop_event.is_set():
            frame = frames[idx % len(frames)]
            print(f"\r[{frame}] {message}...", end="", flush=True)
            idx += 1
            stop_event.wait(0.1)

    thread = threading.Thread(target=_spinner, daemon=True)
    thread.start()
    try:
        result = fn(*args, **kwargs)
    finally:
        stop_event.set()
        thread.join(timeout=1.0)
        print("\r" + " " * (len(message) + 10) + "\r", end="", flush=True)
    return result


def _prompt_yes_no(prompt: str, default: bool = False) -> bool:
    """Prompt user for yes/no input."""
    suffix = "[Y/n]" if default else "[y/N]"
    while True:
        response = input(f"{prompt} {suffix} ").strip().lower()
        if not response:
            return default
        if response in ("y", "yes"):
            return True
        if response in ("n", "no"):
            return False
        print("Please enter 'y' or 'n'")


def _prompt_string(prompt: str, default: str | None = None, required: bool = True) -> str:
    """Prompt user for string input."""
    suffix = f" [{default}]" if default else ""
    while True:
        response = input(f"{prompt}{suffix}: ").strip()
        if not response:
            if default:
                return default
            if not required:
                return ""
            print("This field is required.")
            continue
        return response


def _prompt_choice(prompt: str, options: list[tuple[str, str]], default: int = 1) -> str:
    """Prompt user to select from numbered options.

    Args:
        prompt: The prompt to display
        options: List of (value, description) tuples
        default: Default option number (1-indexed)

    Returns:
        The selected value
    """
    print(prompt)
    for i, (_, desc) in enumerate(options, 1):
        marker = "*" if i == default else " "
        print(f"  {marker}[{i}] {desc}")

    while True:
        response = input(f"Enter choice [1-{len(options)}]: ").strip()
        if not response:
            return options[default - 1][0]
        try:
            choice = int(response)
            if 1 <= choice <= len(options):
                return options[choice - 1][0]
        except ValueError:
            pass
        print(f"Please enter a number between 1 and {len(options)}")



def _print_aws_setup_instructions(profile: str | None, region: str | None) -> None:
    """Print instructions for setting up AWS credentials."""
    print()
    print("To verify your AWS credentials:")
    print(f"  AWS_PROFILE={profile or 'default'} aws sts get-caller-identity --region {region or 'us-east-1'}")
    print()


def _test_aws_credentials(profile: str | None, region: str | None) -> tuple[bool, str]:
    """Test AWS credentials using sts get-caller-identity.

    Returns:
        Tuple of (success, message)
    """
    try:
        import boto3

        session = boto3.Session(profile_name=profile, region_name=region)
        sts = session.client("sts")
        identity = sts.get_caller_identity()
        account = identity.get("Account", "unknown")
        arn = identity.get("Arn", "unknown")
        return True, f"Account: {account}, Identity: {arn}"
    except Exception as exc:
        return False, str(exc)


def _test_nova_act_permissions(profile: str | None, region: str | None) -> tuple[bool, str]:
    """Test Nova Act permissions by listing workflow definitions.

    Returns:
        Tuple of (success, message)
    """
    try:
        import boto3

        session = boto3.Session(profile_name=profile, region_name=region)
        client = session.client("nova-act")
        # Just try to list - this validates permissions
        client.list_workflow_definitions(maxResults=1)
        return True, "Nova Act API access confirmed"
    except Exception as exc:
        return False, str(exc)


def _test_agentcore(profile: str | None, region: str | None, role_arn: str | None) -> tuple[bool, str]:
    """Test AgentCore permissions.

    Returns:
        Tuple of (success, message)
    """
    if not role_arn:
        return False, "No execution role ARN configured"

    try:
        import boto3

        session = boto3.Session(profile_name=profile, region_name=region)
        # Verify the role exists
        iam = session.client("iam")
        role_name = role_arn.split("/")[-1]
        iam.get_role(RoleName=role_name)

        # Try to list browsers
        client = session.client("bedrock-agentcore-control")
        client.list_browsers(maxResults=1)
        return True, "AgentCore API access confirmed"
    except Exception as exc:
        return False, str(exc)


def _create_agentcore_role(
    profile: str | None, region: str | None, role_name: str = "nova-act-mcp-browser-role"
) -> tuple[bool, str, bool]:
    """Create AgentCore execution role.

    Returns:
        Tuple of (success, role_arn or error message, was_created)
    """
    try:
        from amazon_nova_act_mcp.modules import agentcore

        result = agentcore.create_execution_role(
            role_name=role_name,
            aws_region=region or "us-east-1",
            aws_profile=profile,
            dry_run=False,
        )

        status = result.get("status")
        if status == "exists":
            return True, result.get("role_arn", ""), False
        if status == "created":
            return True, result.get("role_arn", ""), True
        return False, result.get("message", "Unknown error"), False
    except Exception as exc:
        return False, str(exc), False


def _list_s3_buckets(aws_profile: str | None = None) -> list[str]:
    """List S3 bucket names in the account.

    Returns:
        Sorted list of bucket names, or empty list on failure.
    """
    import boto3

    session = boto3.Session(profile_name=aws_profile)
    s3 = session.client("s3")
    response = s3.list_buckets()
    return sorted(b["Name"] for b in response.get("Buckets", []))


def _sync_chrome_profile() -> tuple[bool, str]:
    """Sync Chrome profile for authenticated sessions.

    Returns:
        Tuple of (success, message)
    """
    return sync_chrome_profile()


def _read_json_file(path: Path) -> dict[str, Any]:
    """Read JSON file, returning empty dict if not exists or invalid."""
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _read_configured_env(path: Path) -> dict[str, str]:
    """Read configured env vars for this MCP server from an MCP config file."""
    config = _read_json_file(path)
    server_config = config.get("mcpServers", {}).get(MCP_SERVER_NAME, {})
    env = server_config.get("env", {})
    if not isinstance(env, dict):
        return {}
    return {str(k): str(v) for k, v in env.items() if isinstance(k, str) and isinstance(v, str)}


def _detect_persisted_env_value(env_name: str, project_path: Path | None = None) -> tuple[str | None, str | None]:
    """Detect a persisted env var from known MCP config files.

    Returns:
        Tuple of (value, source_description)
    """
    candidates: list[tuple[str, Path]] = []
    if project_path is not None:
        candidates.append(("local project", project_path / ".mcp.json"))
    candidates.extend([
        ("Claude Code", CLAUDE_CODE_CONFIG),
        ("Kiro", KIRO_CONFIG),
    ])

    for source, path in candidates:
        value = _read_configured_env(path).get(env_name)
        if value and value.strip():
            return value.strip(), source
    return None, None


def _write_json_file(path: Path, data: dict[str, Any]) -> None:
    """Write JSON file with backup."""
    if path.exists():
        backup_path = path.with_suffix(path.suffix + ".bak")
        shutil.copy2(path, backup_path)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _build_mcp_config(
    env_vars: Mapping[str, str | None],
    install_method: str | None = None,
) -> dict[str, Any]:
    """Build MCP server config with env vars.

    Args:
        env_vars: Environment variables to include in the config
        install_method: How the server was installed ("uvx", "pip", or "local").
                       If None, auto-detects from the running process.
    """
    if install_method is None:
        install_method = _detect_install_method()

    if install_method == "uvx":
        config: dict[str, Any] = {
            "command": "uvx",
            "args": [MCP_SERVER_COMMAND],
        }
    elif install_method == "local":
        config = {
            "command": f".venv/bin/{MCP_SERVER_COMMAND}",
            "args": [],
        }
    else:  # pip
        config = {
            "command": MCP_SERVER_COMMAND,
            "args": [],
        }

    # Only include non-empty env vars
    env = {k: v for k, v in env_vars.items() if v}
    if env:
        config["env"] = env

    return config


def _merge_env_vars(
    existing: dict[str, str],
    new: dict[str, str],
    keys_to_remove: list[str] | None = None,
) -> dict[str, str]:
    """Merge new env vars into existing, preserving existing values not in new.

    Args:
        existing: Existing env vars
        new: New env vars to add/update
        keys_to_remove: Keys to explicitly remove from the result
    """
    merged = dict(existing)
    merged.update(new)
    if keys_to_remove:
        for key in keys_to_remove:
            merged.pop(key, None)
    return merged


def _configure_claude_code(
    env_vars: dict[str, str],
    keys_to_remove: list[str] | None = None,
) -> tuple[bool, str]:
    """Configure Claude Code with nova-act-mcp server.

    Merges new env vars with existing configuration (additive).

    Returns:
        Tuple of (success, message)
    """
    try:
        config = _read_json_file(CLAUDE_CODE_CONFIG)

        # Ensure mcpServers exists
        if "mcpServers" not in config:
            config["mcpServers"] = {}

        # Get existing env vars for this server (if any)
        existing_env: dict[str, str] = {}
        if MCP_SERVER_NAME in config["mcpServers"]:
            existing_env = config["mcpServers"][MCP_SERVER_NAME].get("env", {})

        # Merge: new values override existing, but existing values not in new are preserved
        merged_env = _merge_env_vars(existing_env, env_vars, keys_to_remove)

        # Add/update nova-act-mcp with merged env
        config["mcpServers"][MCP_SERVER_NAME] = _build_mcp_config(merged_env)

        _write_json_file(CLAUDE_CODE_CONFIG, config)
        return True, f"Configured {CLAUDE_CODE_CONFIG}"
    except Exception as exc:
        return False, str(exc)


def _configure_kiro(
    env_vars: dict[str, str],
    keys_to_remove: list[str] | None = None,
) -> tuple[bool, str]:
    """Configure Kiro with nova-act-mcp server.

    Merges new env vars with existing configuration (additive).

    Returns:
        Tuple of (success, message)
    """
    try:
        KIRO_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config = _read_json_file(KIRO_CONFIG)

        # Ensure mcpServers exists
        if "mcpServers" not in config:
            config["mcpServers"] = {}

        # Get existing env vars for this server (if any)
        existing_env: dict[str, str] = {}
        if MCP_SERVER_NAME in config["mcpServers"]:
            existing_env = config["mcpServers"][MCP_SERVER_NAME].get("env", {})

        # Merge: new values override existing, but existing values not in new are preserved
        merged_env = _merge_env_vars(existing_env, env_vars, keys_to_remove)

        # Add/update nova-act-mcp with merged env
        config["mcpServers"][MCP_SERVER_NAME] = _build_mcp_config(merged_env)

        _write_json_file(KIRO_CONFIG, config)
        return True, f"Configured {KIRO_CONFIG}"
    except Exception as exc:
        return False, str(exc)


def _configure_local(
    env_vars: dict[str, str],
    project_path: Path,
    keys_to_remove: list[str] | None = None,
) -> tuple[bool, str]:
    """Configure local project .mcp.json for development.

    Uses a relative path to the venv binary for the command.
    Merges new env vars with existing configuration (additive).

    Returns:
        Tuple of (success, message)
    """
    try:
        config_path = project_path / ".mcp.json"
        config = _read_json_file(config_path)

        # Ensure mcpServers exists
        if "mcpServers" not in config:
            config["mcpServers"] = {}

        # Get existing env vars for this server (if any)
        existing_env: dict[str, str] = {}
        if MCP_SERVER_NAME in config["mcpServers"]:
            existing_env = config["mcpServers"][MCP_SERVER_NAME].get("env", {})

        # Merge: new values override existing, but existing values not in new are preserved
        merged_env = _merge_env_vars(existing_env, env_vars, keys_to_remove)

        # Local dev always uses .venv path
        config["mcpServers"][MCP_SERVER_NAME] = _build_mcp_config(merged_env, install_method="local")

        _write_json_file(config_path, config)
        return True, f"Configured {config_path}"
    except Exception as exc:
        return False, str(exc)


def _print_manual_config(env_vars: dict[str, str]) -> None:
    """Print manual configuration instructions."""
    config = _build_mcp_config(env_vars)

    print()
    print("=" * 60)
    print("Add this to your desired MCP client config:")
    print()
    print(f'"{MCP_SERVER_NAME}": ' + json.dumps(config, indent=2))
    print("=" * 60)
    print()
    print("Config file locations:")
    print(f"  Claude Code: {CLAUDE_CODE_CONFIG}")
    print(f"  Kiro:        {KIRO_CONFIG}")


def _parse_clients_arg(raw: str) -> str:
    """Normalize a --clients argument to a selection key.

    Accepts single tokens (skip, local, claude, kiro, both, all)
    or comma-separated lists (claude,kiro -> both).
    """
    token = raw.lower().strip()
    aliases: dict[str, str] = {
        "skip": "skip",
        "local": "local",
        "claude": "claude",
        "claude-code": "claude",
        "claudecode": "claude",
        "kiro": "kiro",
        "both": "both",
        "all": "both",
    }
    if token in aliases:
        return aliases[token]

    parts = {p.strip() for p in token.split(",")}
    if "local" in parts:
        return "local"
    if "claude" in parts and "kiro" in parts:
        return "both"
    if "claude" in parts:
        return "claude"
    if "kiro" in parts:
        return "kiro"
    return "skip"


def _resolve_client_selection(clients_arg: str | None, is_local_dev: bool) -> str:
    """Determine which MCP clients to configure.

    Resolution order: explicit arg -> interactive prompt -> sensible default.
    """
    if clients_arg:
        return _parse_clients_arg(clients_arg)

    cwd = Path.cwd()
    if _is_interactive():
        options: list[tuple[str, str]] = []
        if is_local_dev:
            options.append(("local", f"Local development ({cwd / '.mcp.json'})"))
        options.extend([
            ("claude", f"Claude Code ({CLAUDE_CODE_CONFIG})"),
            ("kiro", f"Kiro ({KIRO_CONFIG})"),
            ("both", "Both Claude Code and Kiro"),
            ("skip", "Skip - I'll configure manually"),
        ])
        default_idx = 1 if is_local_dev else len(options) - 1
        return _prompt_choice(
            "Which MCP clients would you like to configure?",
            options,
            default=default_idx,
        )

    return "local" if is_local_dev else "both"


def _configure_clients(
    env_vars: dict[str, str],
    args: argparse.Namespace,
    keys_to_remove: list[str] | None = None,
) -> str:
    """Configure MCP clients based on args or interactive prompt.

    Returns:
        The client selection made (local, claude, kiro, both, skip)
    """
    cwd = Path.cwd()
    is_local_dev = (cwd / ".venv").is_dir()
    selection = _resolve_client_selection(getattr(args, "clients", None), is_local_dev)

    # Map selection -> (label, config function, extra args)
    targets: list[tuple[str, str, Callable[..., tuple[bool, str]], list[Any]]] = []
    if selection == "local":
        targets.append(("local", "local MCP settings", _configure_local, [env_vars, cwd, keys_to_remove]))
    if selection in ("claude", "both"):
        targets.append(("claude", "Claude Code MCP settings", _configure_claude_code, [env_vars, keys_to_remove]))
    if selection in ("kiro", "both"):
        targets.append(("kiro", "Kiro MCP settings", _configure_kiro, [env_vars, keys_to_remove]))

    for _, label, fn, fn_args in targets:
        success, msg = _run_with_progress(f"Configuring {label}", fn, *fn_args)
        if success:
            _print_success(msg)
        else:
            _print_error(f"{label} configuration failed: {msg}")

    if selection == "skip":
        _print_manual_config(env_vars)

    return selection


def _print_boxed(lines: list[str], title: str | None = None) -> None:
    """Print lines in a box."""
    width = max(len(line) for line in lines) + 4
    if title:
        width = max(width, len(title) + 4)

    print("+" + "-" * width + "+")
    if title:
        print(f"|  {title:<{width - 2}}|")
        print("+" + "-" * width + "+")
    for line in lines:
        print(f"|  {line:<{width - 2}}|")
    print("+" + "-" * width + "+")


def _print_completion(client_selection: str) -> None:
    """Print setup completion message."""
    cwd = Path.cwd()

    _print_header("Setup Complete!")

    print("Nova Act MCP Server has been configured.")
    print()

    if client_selection == "local":
        _print_boxed(
            [
                "1. Restart your MCP client in this project directory",
                "2. Try: 'Use nova-act to search for Claude AI'",
                "",
                f"Config: {cwd / '.mcp.json'}",
            ],
            title="Next Steps",
        )
    elif client_selection != "skip":
        _print_boxed(
            [
                "1. Restart your MCP client (Claude Code or Kiro)",
                "2. Try: 'Use nova-act to search for Claude AI'",
            ],
            title="Next Steps",
        )
    else:
        _print_boxed(
            [
                "1. Add the config above to your MCP client",
                "2. Restart your MCP client",
                "3. Try: 'Use nova-act to search for Claude AI'",
            ],
            title="Next Steps",
        )

    print()


# =============================================================================
# Simple Setup (--configure)
# =============================================================================


def run_simple_setup(args: argparse.Namespace) -> int:
    """Run the simple setup flow: API key + MCP clients.

    This is the fast onboarding path for users with an API key.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success, non-zero for error)
    """
    print()
    print("Nova Act MCP Server - Quick Setup")
    print("=" * 60)

    env_vars: dict[str, str] = {}

    # =========================================================================
    # Step 1: API Key
    # =========================================================================
    _print_header("Step 1: API Key")

    print("Configure your Nova Act API key to get started.")
    print()

    detected_api_key = get_api_key(getattr(args, "api_key", None))

    if detected_api_key:
        masked_key = detected_api_key[:8] + "..." if len(detected_api_key) > 8 else detected_api_key
        print(f"Detected API key: {masked_key}")
        print()

        if not _is_interactive() or _prompt_yes_no("Use this API key?", default=True):
            env_vars[ENV_API_KEY] = detected_api_key
            _print_success("API key configured")
        elif _is_interactive():
            if _prompt_yes_no("Enter a different API key?", default=True):
                api_key = _prompt_string("Nova Act API key", required=True)
                env_vars[ENV_API_KEY] = api_key
                _print_success("API key configured")
            else:
                _print_info("No API key configured")
                print()
                print("For AWS/IAM authentication, run: amazon-nova-act-mcp --configure-aws")
                return 1
    elif _is_interactive():
        print("No API key detected in environment.")
        print()
        if _prompt_yes_no("Enter an API key now?", default=True):
            api_key = _prompt_string("Nova Act API key", required=True)
            env_vars[ENV_API_KEY] = api_key
            _print_success("API key configured")
        else:
            _print_info("No API key configured")
            print()
            print("For AWS/IAM authentication, run: amazon-nova-act-mcp --configure-aws")
            return 1
    else:
        _print_error("No API key found. Set NOVA_ACT_API_KEY or use --api-key.")
        print()
        print("For AWS/IAM authentication, run: amazon-nova-act-mcp --configure-aws")
        return 1

    # =========================================================================
    # Step 2: Chrome Profile Sync (macOS only)
    # =========================================================================
    if platform.system() == "Darwin":
        _print_header("Step 2: Chrome Profile Sync (optional)")

        print("Sync your Chrome profile to use existing login sessions in the browser agent.")
        print("This copies cookies/sessions - useful for accessing authenticated sites.")
        print()
        print("Note: This will briefly quit Chrome if it's running.")
        print()

        if _is_interactive() and _prompt_yes_no("Sync Chrome profile?", default=False):
            success, msg = _run_with_progress("Syncing Chrome profile", _sync_chrome_profile)
            if success:
                _print_success(msg)
            else:
                _print_error(f"Chrome sync failed: {msg}")
                _print_info("You can retry later with: amazon-nova-act-mcp --configure-local-browser")
        else:
            _print_info("Skipping Chrome profile sync")
            _print_info("You can run this later with: amazon-nova-act-mcp --configure-local-browser")

    # =========================================================================
    # Step 3: MCP Client Configuration
    # =========================================================================
    step_num = 3 if platform.system() == "Darwin" else 2
    _print_header(f"Step {step_num}: MCP Client Configuration")

    client_selection = _configure_clients(env_vars, args)

    # =========================================================================
    # Complete
    # =========================================================================
    _print_completion(client_selection)

    print("Auth precedence: API key > AWS/IAM credentials")
    print("  - Your API key will be used for Nova Act authentication")
    print("  - If you also run --configure-aws, AWS credentials will be added")
    print("    but API key still takes priority for Nova Act")
    print()
    print("Tip: For AgentCore cloud browsers (anti-bot bypass), run: amazon-nova-act-mcp --configure-aws")
    print()

    return 0


# =============================================================================
# Local Browser Setup (--configure-local-browser)
# =============================================================================


def run_local_browser_setup(args: argparse.Namespace) -> int:
    """Sync Chrome profile for authenticated local browser sessions (macOS only).

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success, non-zero for error)
    """
    if platform.system() != "Darwin":
        _print_error("Chrome profile sync is only supported on macOS.")
        return 1

    _print_header("Chrome Profile Sync")

    print("Sync your Chrome profile to use existing login sessions.")
    print("This copies cookies/sessions so the browser agent can access authenticated sites.")
    print()
    print("Note: This will briefly quit Chrome if it's running.")
    print()

    if _is_interactive() and not _prompt_yes_no("Proceed?", default=True):
        _print_info("Cancelled.")
        return 0

    success, msg = _run_with_progress("Syncing Chrome profile", _sync_chrome_profile)
    if success:
        _print_success(msg)
        return 0

    _print_error(f"Chrome sync failed: {msg}")
    return 1


# =============================================================================
# Advanced AWS Setup (--configure-aws)
# =============================================================================


def run_aws_setup(args: argparse.Namespace) -> int:
    """Run the advanced AWS setup flow with stepped validation.

    This flow validates each layer before proceeding:
    1. AWS account (STS)
    2. Nova Act service access
    3. AgentCore service access
    4. AgentCore execution role (same account)
    5. AgentCore preference
    6. MCP client configuration

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success, non-zero for error)
    """
    print()
    print("Nova Act MCP Server - AWS Setup")
    print("=" * 60)
    print("This configures AWS/IAM authentication and AgentCore cloud browsers.")

    env_vars: dict[str, str] = {}
    skip_validation = getattr(args, "skip_validation", False)

    # =========================================================================
    # Step 1: AWS Account Validation
    # =========================================================================
    _print_header("Step 1: AWS Account")

    print("First, let's verify your AWS credentials.")
    print()

    args_profile = getattr(args, "aws_profile", None)
    args_region = getattr(args, "aws_region", None)
    detected_profile = detect_aws_profile()
    detected_region = detect_aws_region()

    # Resolve profile
    if args_profile:
        aws_profile = args_profile
    elif detected_profile:
        print(f"Detected AWS_PROFILE: {detected_profile}")
        if _is_interactive() and not _prompt_yes_no("Use this profile?", default=True):
            aws_profile = _prompt_string("AWS profile name", default="default")
        else:
            aws_profile = detected_profile
    elif _is_interactive():
        aws_profile = _prompt_string("AWS profile name", default="default")
    else:
        aws_profile = "default"

    # Resolve region
    if args_region:
        aws_region = args_region
    elif detected_region:
        print(f"Detected AWS_REGION: {detected_region}")
        if _is_interactive() and not _prompt_yes_no("Use this region?", default=True):
            aws_region = _prompt_string("AWS region", default="us-east-1")
        else:
            aws_region = detected_region
    elif _is_interactive():
        aws_region = _prompt_string("AWS region", default="us-east-1")
    else:
        aws_region = "us-east-1"

    # Validate STS
    if not skip_validation:
        print()
        success, msg = _run_with_progress(
            "Validating AWS credentials (sts:GetCallerIdentity)",
            _test_aws_credentials,
            aws_profile,
            aws_region,
        )
        if success:
            _print_success(msg)
        else:
            _print_error(f"AWS credential validation failed: {msg}")
            _print_aws_setup_instructions(aws_profile, aws_region)
            if _is_interactive():
                if not _prompt_yes_no("Continue anyway?", default=False):
                    return 1
            else:
                return 1

    env_vars[ENV_AWS_PROFILE] = aws_profile
    env_vars[ENV_AWS_REGION] = aws_region

    # =========================================================================
    # Check for existing API key
    # =========================================================================
    remove_api_key = False
    existing_api_key, api_key_source = _detect_persisted_env_value(ENV_API_KEY, Path.cwd())

    if existing_api_key and _is_interactive():
        print()
        print(f"Note: An API key is already configured ({api_key_source}).")
        print()
        print("Auth precedence: API key > AWS/IAM")
        print("  - If you keep the API key, it will be used for Nova Act (not AWS/IAM)")
        print("  - AWS credentials will still be used for AgentCore")
        print()
        if _prompt_yes_no("Remove the API key to use AWS/IAM for Nova Act?", default=False):
            remove_api_key = True
            _print_info("API key will be removed from config")
        else:
            _print_info("Keeping API key (will take priority over AWS/IAM for Nova Act)")

    # =========================================================================
    # Step 2: Nova Act Service Validation
    # =========================================================================
    _print_header("Step 2: Nova Act Service")

    print("Checking Nova Act API access...")
    print()

    if not skip_validation:
        success, msg = _run_with_progress(
            "Validating Nova Act permissions (nova-act:ListWorkflowDefinitions)",
            _test_nova_act_permissions,
            aws_profile,
            aws_region,
        )
        if success:
            _print_success(msg)
        else:
            _print_error(f"Nova Act validation failed: {msg}")
            print()
            print("To verify manually:")
            print(f"  AWS_PROFILE={aws_profile} aws nova-act list-workflow-definitions --region {aws_region}")
            print()
            if _is_interactive():
                if not _prompt_yes_no("Continue anyway?", default=False):
                    return 1
            else:
                return 1
    else:
        _print_info("Skipping Nova Act validation (--skip-validation)")

    # =========================================================================
    # Step 3: AgentCore Service Validation
    # =========================================================================
    _print_header("Step 3: AgentCore Service")

    print("AgentCore provides cloud browsers with anti-bot bypass capabilities.")
    print("It's useful for sites with Cloudflare protection or CAPTCHAs.")
    print()

    agentcore_available = False
    if not skip_validation:
        # Just test if we can list browsers (doesn't require a role yet)
        try:
            import boto3
            session = boto3.Session(profile_name=aws_profile, region_name=aws_region)
            client = session.client("bedrock-agentcore-control")
            client.list_browsers(maxResults=1)
            agentcore_available = True
            _print_success("AgentCore API access confirmed")
        except Exception as exc:
            _print_error(f"AgentCore API not accessible: {exc}")
            print()
            print("AgentCore may not be enabled for your account or region.")
            if _is_interactive():
                if not _prompt_yes_no("Continue without AgentCore?", default=True):
                    return 1
    else:
        _print_info("Skipping AgentCore validation (--skip-validation)")
        agentcore_available = True  # Assume available if skipping

    # =========================================================================
    # Step 4: AgentCore Execution Role
    # =========================================================================
    agentcore_configured = False

    if agentcore_available:
        _print_header("Step 4: AgentCore Execution Role")

        print("AgentCore needs an IAM role to operate browsers in your account.")
        print()
        print("How it works:")
        print("  - You create an IAM role in YOUR account")
        print("  - The role has a trust policy allowing 'bedrock-agentcore.amazonaws.com'")
        print("  - When you start an AgentCore session, AWS assumes this role")
        print("  - The role must be in the SAME account as your credentials")
        print()

        # Check for existing role ARN
        provided_role_arn = get_agentcore_execution_role_arn(
            getattr(args, "agentcore_role_arn", None)
        )
        persisted_role_arn, persisted_source = _detect_persisted_env_value(ENV_AGENTCORE_ROLE_ARN, Path.cwd())
        current_role_arn = provided_role_arn or persisted_role_arn

        if current_role_arn:
            source = "argument/environment" if provided_role_arn else persisted_source
            print(f"Found existing role ({source}): {current_role_arn}")
            print()

            if _is_interactive():
                choice = _prompt_choice(
                    "What would you like to do?",
                    [
                        ("keep", "Use this role"),
                        ("existing", "Enter a different role ARN"),
                        ("create", "Create/verify the managed role (nova-act-mcp-browser-role)"),
                        ("skip", "Skip AgentCore setup"),
                    ],
                    default=1,
                )
            else:
                choice = "keep"
        else:
            if _is_interactive():
                choice = _prompt_choice(
                    "How would you like to configure the execution role?",
                    [
                        ("create", "Create/verify the managed role (nova-act-mcp-browser-role)"),
                        ("existing", "Use an existing role ARN"),
                        ("skip", "Skip AgentCore setup"),
                    ],
                    default=1,
                )
            else:
                # Non-interactive without a role: try to create
                choice = "create"

        if choice == "keep" and current_role_arn:
            if not skip_validation:
                success, msg = _run_with_progress(
                    "Validating role",
                    _test_agentcore,
                    aws_profile,
                    aws_region,
                    current_role_arn,
                )
                if success:
                    env_vars[ENV_AGENTCORE_ROLE_ARN] = current_role_arn
                    agentcore_configured = True
                    _print_success("AgentCore role validated")
                else:
                    _print_error(f"Role validation failed: {msg}")
            else:
                env_vars[ENV_AGENTCORE_ROLE_ARN] = current_role_arn
                agentcore_configured = True
                _print_info("Using role without validation")

        elif choice == "existing":
            role_arn = _prompt_string("AgentCore execution role ARN", required=True)
            if not skip_validation:
                success, msg = _run_with_progress(
                    "Validating role",
                    _test_agentcore,
                    aws_profile,
                    aws_region,
                    role_arn,
                )
                if success:
                    env_vars[ENV_AGENTCORE_ROLE_ARN] = role_arn
                    agentcore_configured = True
                    _print_success("AgentCore role validated")
                else:
                    _print_error(f"Role validation failed: {msg}")
                    if _is_interactive() and _prompt_yes_no("Save anyway?", default=False):
                        env_vars[ENV_AGENTCORE_ROLE_ARN] = role_arn
                        agentcore_configured = True
            else:
                env_vars[ENV_AGENTCORE_ROLE_ARN] = role_arn
                agentcore_configured = True
                _print_info("Using role without validation")

        elif choice == "create":
            success, result, was_created = _run_with_progress(
                "Creating/verifying managed role",
                _create_agentcore_role,
                aws_profile,
                aws_region,
            )
            if success:
                if was_created:
                    _print_success(f"Created role: {result}")
                else:
                    _print_success(f"Using existing role: {result}")
                env_vars[ENV_AGENTCORE_ROLE_ARN] = result
                agentcore_configured = True
            else:
                _print_error(f"Failed to create role: {result}")
                _print_info("You may need iam:CreateRole permission, or use an existing role.")

        else:
            _print_info("Skipping AgentCore setup")

    # =========================================================================
    # Step 5: AgentCore Preference
    # =========================================================================
    if agentcore_configured:
        _print_header("Step 5: AgentCore Preference")

        print("You can set AgentCore as the default browser backend.")
        print("This is recommended for headless/remote environments without a display.")
        print()

        prefer_arg = getattr(args, "prefer_agentcore", False)
        if prefer_arg:
            env_vars[ENV_PREFER_AGENTCORE] = "true"
            _print_success("AgentCore set as preferred")
        elif _is_interactive():
            if _prompt_yes_no("Set AgentCore as the default browser backend?", default=False):
                env_vars[ENV_PREFER_AGENTCORE] = "true"
                _print_success("AgentCore set as preferred")
            else:
                _print_info("Local browser is default (use session_create_agentcore for cloud)")
        else:
            _print_info("Use --prefer-agentcore to set AgentCore as default")

    # =========================================================================
    # Step 6: S3 Export Bucket (optional)
    # =========================================================================
    _print_header("Step 6: S3 Export Bucket (optional)")

    print("Nova Act can export session artifacts (logs, videos) to S3.")
    print("If you configure a bucket, new workflow definitions will use it automatically.")
    print()

    existing_bucket = get_s3_export_bucket()
    if existing_bucket:
        print(f"Existing bucket configured: {existing_bucket}")
        if not _is_interactive() or _prompt_yes_no("Keep this bucket?", default=True):
            env_vars[ENV_S3_EXPORT_BUCKET] = existing_bucket
            _print_success(f"Using existing bucket: {existing_bucket}")
        else:
            existing_bucket = None

    if not existing_bucket:
        if _is_interactive() and _prompt_yes_no("Configure an S3 export bucket?", default=False):
            # List buckets so the user can pick one
            try:
                buckets = _run_with_progress(
                    "Listing S3 buckets",
                    _list_s3_buckets,
                    aws_profile,
                )
            except Exception as exc:
                _print_error(f"Failed to list buckets: {exc}")
                buckets = []

            if buckets:
                print()
                print("Your S3 buckets:")
                for i, name in enumerate(buckets, 1):
                    print(f"  [{i}] {name}")
                print(f"  [{len(buckets) + 1}] Enter a bucket name manually")
                print()

                while True:
                    response = input(f"Select a bucket [1-{len(buckets) + 1}]: ").strip()
                    if not response:
                        continue
                    try:
                        choice_idx = int(response)
                        if 1 <= choice_idx <= len(buckets):
                            env_vars[ENV_S3_EXPORT_BUCKET] = buckets[choice_idx - 1]
                            _print_success(f"Using bucket: {buckets[choice_idx - 1]}")
                            break
                        if choice_idx == len(buckets) + 1:
                            bucket_name = _prompt_string("Bucket name", required=True)
                            env_vars[ENV_S3_EXPORT_BUCKET] = bucket_name
                            _print_success(f"Using bucket: {bucket_name}")
                            break
                    except ValueError:
                        pass
                    print(f"Please enter a number between 1 and {len(buckets) + 1}")
            else:
                bucket_name = _prompt_string("Bucket name", required=False)
                if bucket_name:
                    env_vars[ENV_S3_EXPORT_BUCKET] = bucket_name
                    _print_success(f"Using bucket: {bucket_name}")
                else:
                    _print_info("Skipping S3 bucket setup")

            if ENV_S3_EXPORT_BUCKET not in env_vars:
                print()
                print("To create a bucket manually:")
                print(f"  aws s3 mb s3://<bucket-name> --region {aws_region}")
                print(f"  Then set NOVA_ACT_S3_EXPORT_BUCKET=<bucket-name>")
        else:
            _print_info("Skipping S3 bucket setup")

    # =========================================================================
    # Step 7: Chrome Profile Sync (macOS only)
    # =========================================================================
    if platform.system() == "Darwin":
        _print_header("Step 7: Chrome Profile Sync (optional)")

        print("Sync your Chrome profile to use existing login sessions in the browser agent.")
        print("This copies cookies/sessions - useful for accessing authenticated sites.")
        print()
        print("Note: This will briefly quit Chrome if it's running.")
        print()

        if _is_interactive() and _prompt_yes_no("Sync Chrome profile?", default=False):
            success, msg = _run_with_progress("Syncing Chrome profile", _sync_chrome_profile)
            if success:
                _print_success(msg)
            else:
                _print_error(f"Chrome sync failed: {msg}")
                _print_info("You can retry later with: amazon-nova-act-mcp --configure-local-browser")
        else:
            _print_info("Skipping Chrome profile sync")
            _print_info("You can run this later with: amazon-nova-act-mcp --configure-local-browser")

    # =========================================================================
    # Step 8: MCP Client Configuration
    # =========================================================================
    step_num = 8 if platform.system() == "Darwin" else 7
    _print_header(f"Step {step_num}: MCP Client Configuration")

    # Build list of keys to remove (if user chose to remove API key)
    keys_to_remove = [ENV_API_KEY] if remove_api_key else None
    client_selection = _configure_clients(env_vars, args, keys_to_remove)

    # =========================================================================
    # Complete
    # =========================================================================
    _print_completion(client_selection)

    if remove_api_key:
        print("API key removed - AWS/IAM will be used for Nova Act authentication.")
    else:
        print("Auth precedence: API key > AWS/IAM credentials")
        print("  - If you also have an API key configured (via --configure), it takes priority")
        print("  - AWS credentials are always used for AgentCore, regardless of Nova Act auth")
    print()

    if agentcore_configured:
        print("AgentCore is ready! Use session_create_agentcore() for anti-bot bypass.")
    else:
        print("AgentCore not configured. You can re-run --configure-aws later to set it up.")
    print()

    return 0

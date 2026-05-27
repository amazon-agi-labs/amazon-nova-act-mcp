"""Helpers for local browser profile management."""

from __future__ import annotations

import platform

from amazon_nova_act_mcp.modules.settings import DEFAULT_CHROME_USER_DATA_DIR


def sync_chrome_profile() -> tuple[bool, str]:
    """Sync the user's default Chrome profile into the Nova Act profile directory."""
    if platform.system() != "Darwin":
        return False, "Chrome profile sync is only supported on macOS."

    try:
        from nova_act import rsync_from_default_user_data

        DEFAULT_CHROME_USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
        rsync_from_default_user_data(str(DEFAULT_CHROME_USER_DATA_DIR))
        return True, f"Profile synced to {DEFAULT_CHROME_USER_DATA_DIR}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)

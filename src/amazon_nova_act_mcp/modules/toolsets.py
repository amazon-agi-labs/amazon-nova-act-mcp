"""Toolset registry — maps toolset names to their tool functions.

Each toolset is a named collection of MCP tools that can be enabled via --toolsets.
Adding a new toolset: define a branch in get_toolset() that returns a Toolset.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Toolset:
    name: str
    tools: tuple[Callable, ...]


def get_toolset(name: str) -> Toolset:
    """Return the Toolset for a given name. Raises ValueError if unknown."""
    if name == "ui-verification":
        from amazon_nova_act_mcp.ui_verification import (
            click,
            evaluate_js,
            hover,
            navigate,
            press_key,
            scroll,
            type_text,
            verify_accessibility,
            verify_components,
            verify_platform_conventions,
            verify_project_rules,
            verify_visual_style,
        )

        return Toolset(
            name=name,
            tools=(
                click,
                evaluate_js,
                hover,
                navigate,
                press_key,
                scroll,
                type_text,
                verify_accessibility,
                verify_components,
                verify_platform_conventions,
                verify_project_rules,
                verify_visual_style,
            ),
        )

    raise ValueError(f"Unknown toolset: {name}")

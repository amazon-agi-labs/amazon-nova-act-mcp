"""CLI entry point for Nova Act MCP Server.

Usage:
    amazon-nova-act-mcp                          # Start the MCP server (stdio)
    amazon-nova-act-mcp --configure              # Quick setup: API key + MCP client
    amazon-nova-act-mcp --configure-aws          # Advanced setup: IAM + AgentCore + MCP client
    amazon-nova-act-mcp --configure-local-browser # Re-sync Chrome profile (macOS)

Note: Chrome profile sync is offered during --configure and --configure-aws on macOS.
      Use --configure-local-browser to re-sync after initial setup.
"""

from __future__ import annotations

import argparse
import logging

from amazon_nova_act_mcp.modules.settings import ARTIFACT_ROOT


def main() -> None:
    parser = argparse.ArgumentParser(description="Nova Act MCP Server")

    # Setup commands (mutually exclusive)
    setup_group = parser.add_mutually_exclusive_group()
    setup_group.add_argument(
        "--configure",
        action="store_true",
        help="Quick setup: API key + MCP client",
    )
    setup_group.add_argument(
        "--configure-aws",
        action="store_true",
        help="Advanced setup: AWS/IAM auth + AgentCore browser + MCP client",
    )
    setup_group.add_argument(
        "--configure-local-browser",
        action="store_true",
        help="Re-sync Chrome profile for authenticated browser sessions (macOS)",
    )

    # Flags for --configure (simple setup)
    parser.add_argument("--api-key", help="Nova Act API key")
    parser.add_argument("--clients", help="Clients to configure: claude,kiro,both,local,skip")

    # Flags for --configure-aws (advanced setup)
    parser.add_argument("--aws-profile", help="AWS profile name")
    parser.add_argument("--aws-region", help="AWS region")
    parser.add_argument("--agentcore-role-arn", help="AgentCore execution role ARN")
    parser.add_argument("--prefer-agentcore", action="store_true", help="Set AgentCore as default browser backend")
    parser.add_argument("--skip-validation", action="store_true", help="Skip credential validation steps")

    # Runtime flags
    parser.add_argument(
        "--toolsets",
        nargs="+",
        default=[],
        choices=["ui-verification"],
        help="Enable additional toolsets: ui-verification",
    )

    args = parser.parse_args()

    if args.configure:
        from amazon_nova_act_mcp.setup_wizard import run_simple_setup

        raise SystemExit(run_simple_setup(args))

    if args.configure_aws:
        from amazon_nova_act_mcp.setup_wizard import run_aws_setup

        raise SystemExit(run_aws_setup(args))

    if args.configure_local_browser:
        from amazon_nova_act_mcp.setup_wizard import run_local_browser_setup

        raise SystemExit(run_local_browser_setup(args))

    # Default: start the MCP server
    logging.basicConfig(level=logging.INFO)
    ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)

    from amazon_nova_act_mcp.modules.state import initialize

    initialize(toolsets=args.toolsets)

    from amazon_nova_act_mcp.server import register_toolsets, mcp

    register_toolsets()

    mcp.run()


if __name__ == "__main__":
    main()

"""Stable entry point for the MCP server: `python -m vaurien_atlas.mcp_server`.

The server lives in vaurien_atlas.assistant.mcp_server; this module keeps the
name registered in Claude Code and Claude Desktop.
"""

from vaurien_atlas.assistant.mcp_server import main

if __name__ == "__main__":
    main()

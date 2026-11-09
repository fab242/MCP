"""Single-user OAuth 2.1 gateway in front of the read-only Unraid MCP.

Standard library only. It lets claude.ai custom connectors (which require
OAuth with dynamic client registration and PKCE) reach the unchanged
read-only MCP. The gateway itself is the only public component; it swaps a
verified short-lived access token for the existing static upstream bearer.
"""

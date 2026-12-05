"""MCP connector: lets Claude search and read the course material.

`server.build_server()` defines the tools, `app.create_mcp_app()` wraps them in an
HTTP app (Streamable HTTP) at /mcp. `athena.web` mounts it and puts the bearer-token
check (`app.BearerAuth`) in front of it.
"""

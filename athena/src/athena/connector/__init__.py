"""MCP connector: lets Claude search and read the course material.

`server.build_server()` defines the tools, `app.create_app()` wraps them in an
HTTP app (Streamable HTTP) with bearer-token authentication.
"""

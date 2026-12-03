"""MCP adapter: run an MCP server and register its tools in AgentLab's ToolRegistry.

Once registered, MCP tools behave exactly like built-ins: each call goes through the policy
gate (allowlist + tier + approval), the budget, the cost guard and the tracer.

Key ideas:
- Tool names are prefixed with the server name ("notes_add_note") so two servers can't clash.
- YOU decide each tool's risk level in agents.toml. A server's own description of itself is
  never trusted for safety decisions (OWASP ASI04: agentic supply chain).
- Results are wrapped as untrusted content, like web pages: a server could return text that
  tries to give the model instructions.

The MCP Python SDK is async, while AgentLab's agent loop is plain synchronous code. The bridge
runs one asyncio event loop per server in a background thread, keeps the session open, and
submits calls to it with asyncio.run_coroutine_threadsafe.
"""

from __future__ import annotations

import asyncio
import atexit
import os
import sys
import threading
from pathlib import Path
from typing import Any

from .tools import RISKS, Tool, ToolRegistry, truncate, wrap_untrusted


class MCPServerConnection:
    def __init__(self, name: str, command: list[str], cwd: str | Path | None = None,
                 env: dict[str, str] | None = None, timeout: float = 60):
        try:
            from mcp import ClientSession, StdioServerParameters  # noqa: F401
        except ImportError as e:
            raise RuntimeError('MCP support needs the mcp package: pip install -e ".[mcp]"') from e
        if command and command[0] in ("python", "python3", "py"):
            command = [sys.executable, *command[1:]]  # same Python as AgentLab (the venv)
        self.name, self.command, self.timeout = name, command, timeout
        self.cwd = str(cwd) if cwd else None
        self.env = {**os.environ, **(env or {})}
        self.tools: list[Any] = []
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._stop: asyncio.Event | None = None
        self._session = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name=f"mcp-{name}", daemon=True)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> "MCPServerConnection":
        self._thread.start()
        if not self._ready.wait(self.timeout):
            raise RuntimeError(f"MCP server '{self.name}' did not start within {self.timeout:.0f}s")
        if self._error:
            raise RuntimeError(f"MCP server '{self.name}' failed to start: {self._error}") from self._error
        atexit.register(self.close)
        return self

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._main())

    async def _main(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        self._stop = asyncio.Event()
        params = StdioServerParameters(command=self.command[0], args=self.command[1:], env=self.env, cwd=self.cwd)
        try:
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self.tools = list((await session.list_tools()).tools)
                    self._session = session
                    self._ready.set()
                    await self._stop.wait()
        except BaseException as e:  # report startup failures to the waiting thread
            self._error = e
            self._ready.set()

    def close(self) -> None:
        if self._stop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._stop.set)
            self._thread.join(timeout=5)

    # ------------------------------------------------------------------ calls
    def call(self, tool: str, args: dict[str, Any]) -> tuple[str, bool]:
        if self._session is None:
            raise RuntimeError(f"MCP server '{self.name}' is not running")
        future = asyncio.run_coroutine_threadsafe(self._session.call_tool(tool, args), self._loop)
        result = future.result(timeout=self.timeout)
        parts = []
        for block in getattr(result, "content", None) or []:
            text = getattr(block, "text", None)
            parts.append(text if text is not None else f"[{getattr(block, 'type', 'content')} omitted]")
        return "\n".join(parts) or "(no content)", bool(getattr(result, "is_error", False))


def register_mcp_server(registry: ToolRegistry, name: str, command: list[str], risks: dict[str, str],
                        default_risk: str = "external", cwd: str | Path | None = None,
                        env: dict[str, str] | None = None) -> tuple[MCPServerConnection, list[str]]:
    """Start the server, register every tool it offers, and return the connection and tool names."""
    if default_risk not in RISKS:
        raise ValueError(f"default_risk must be one of {RISKS}")
    conn = MCPServerConnection(name, command, cwd=cwd, env=env).start()
    names = []
    for t in conn.tools:
        risk = risks.get(t.name, default_risk)
        if risk not in RISKS:
            raise ValueError(f"[mcp_servers.{name}.risks] {t.name} = '{risk}' must be one of {RISKS}")
        schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {"type": "object", "properties": {}}
        schema = {k: v for k, v in schema.items() if k != "title"}

        def fn(_tool=t.name, **args: Any) -> str:
            text, is_error = conn.call(_tool, args)
            text = wrap_untrusted(f"mcp:{name}/{_tool}", truncate(text))
            if is_error:
                raise RuntimeError(text)
            return text

        full = f"{name}_{t.name}"
        registry.register(Tool(full, (t.description or t.name).strip(), schema, risk, fn))
        names.append(full)
    return conn, names

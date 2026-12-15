"""Code Mode: give the model one tool that runs Python, with the other tools as functions.

Cloudflare's observation is that models handle tools better when those tools are presented as
a programming API than as tool-call schemas, because they have seen far more code than
tool-call JSON. The saving is round trips: five tool calls become one script, so the model
deliberates once instead of five times. On a local model at ~35 s of thinking per turn, that
is the difference between three minutes and forty.

The policy gate still runs. Every tool function here is wrapped, so a call made from inside
generated code is checked, charged and traced exactly as a direct tool call would be - the
agent's tier and allowlist mean the same thing in both modes. That is the part worth getting
right: Code Mode changes how tools are *offered*, not who is allowed to use them.

What it does not give you is isolation. The code runs in this process, with AgentLab's own
privileges, so a determined script can reach past the gate (`import os` and so on). That is
no worse than `run_python`, which already executes model-written files, but it is not a
sandbox and should not be pointed at anything you would mind losing. Cloudflare's own
implementation runs each snippet in a throwaway isolate, which is the real answer.
"""

from __future__ import annotations

import builtins as _builtins
import contextlib
import inspect
import io
import os
import sys
import traceback
from typing import Any

from .policy import PolicyGate
from .tools import Tool, truncate

_PY_TYPES = {"string": "str", "integer": "int", "number": "float",
             "boolean": "bool", "array": "list", "object": "dict"}

RISK_ORDER = ("read", "write", "execute", "external")


def python_api(tools: list[Tool]) -> str:
    """Render the tools as Python signatures - the whole API the model is given."""
    lines = []
    for t in tools:
        props = t.parameters.get("properties", {})
        required = set(t.parameters.get("required", list(props)))
        params = []
        for name, spec in props.items():
            hint = _PY_TYPES.get(spec.get("type", "string"), "str")
            params.append(f"{name}: {hint}" if name in required else f"{name}: {hint} = ...")
        lines.append(f"def {t.name}({', '.join(params)}) -> str:\n"
                     f"    \"\"\"{t.description.strip()}\"\"\"")
    return "\n".join(lines)


@contextlib.contextmanager
def _in(directory):
    """Run with the workspace as the working directory.

    run_python gets this for free: it spawns a subprocess with cwd set. exec() does not - it
    inherits AgentLab's own directory, so a script that wrote `open("out.txt", "w")` instead
    of calling write_file() put the file in the project root, outside the sandbox and next to
    the config. Plain file I/O in generated code has to land in the workspace like everything else.
    """
    if directory is None:
        yield
        return
    os.makedirs(directory, exist_ok=True)
    previous = os.getcwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(previous)


def build_code_tool(tools: list[Tool], policy: PolicyGate, agent: str, tier: int,
                    budget: Any, tracer: Any, workspace: Any = None) -> Tool:
    """One tool, `run_code`, exposing `tools` as functions the generated code can call."""
    allowlist = [t.name for t in tools]
    root = getattr(workspace, "root", None)

    def trace(**kw: Any) -> None:
        """Observability must not be able to break the work it is observing."""
        try:
            tracer.event("tool_call", agent, via="code", **kw)
        except Exception as e:                      # noqa: BLE001 - a broken trace is not a failed task
            print(f"[trace failed: {type(e).__name__}: {e}]", file=sys.stderr)

    def gated(tool: Tool):
        signature = inspect.signature(tool.fn)

        def call(*args: Any, **kwargs: Any) -> str:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            kw = dict(bound.arguments)
            budget.reserve(tool_calls=1)        # atomic: see Budget.reserve
            decision = policy.check(agent, tier, allowlist, tool.name, tool.risk, kw)
            if not decision.allowed:
                trace(tool=tool.name, risk=tool.risk, args=kw, decision=decision.how,
                      is_error=True, result=decision.reason)
                raise PermissionError(f"{tool.name} not allowed: {decision.reason}")
            result = tool.fn(**kw)
            trace(tool=tool.name, risk=tool.risk, args=kw, decision=decision.how,
                  is_error=False, result=truncate(str(result), 2000))
            return result

        call.__name__ = tool.name
        call.__doc__ = tool.description
        return call

    def gated_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any):
        """`open` for generated code: same behaviour, but the gate sees it.

        Code Mode offered gated functions and the model used plain `open()` instead - on the
        heavy eval the gate saw one approved run_code covering a thousand rows and three files
        written. Offering a safe path is not the same as requiring one. This routes file I/O
        through the same tier check, budget and trace as any tool, and confines it to the
        workspace, while staying a normal file object so csv, json and the rest still work.
        """
        risk = "read" if mode[:1] == "r" and "+" not in mode else "write"
        budget.reserve(tool_calls=1)            # atomic: see Budget.reserve
        decision = policy.check(agent, tier, allowlist + ["open"], "open", risk,
                                {"path": str(file), "mode": mode})
        trace(tool="open", risk=risk, args={"path": str(file), "mode": mode},
              decision=decision.how, is_error=not decision.allowed,
              result="" if decision.allowed else decision.reason)
        if not decision.allowed:
            raise PermissionError(f"open({file!r}, {mode!r}) not allowed: {decision.reason}")
        target = workspace.resolve(str(file)) if workspace is not None else file
        return _builtins.open(target, mode, *args, **kwargs)

    safe_builtins = dict(vars(_builtins))
    safe_builtins["open"] = gated_open
    namespace_template = {t.name: gated(t) for t in tools}
    api = python_api(tools)
    worst = max((RISK_ORDER.index(t.risk) for t in tools), default=2)

    def run_code(code: str) -> str:
        out = io.StringIO()
        env: dict[str, Any] = {"__name__": "__agent__", "__builtins__": safe_builtins,
                               **namespace_template}
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), _in(root):
                exec(code, env)  # noqa: S102 - documented above; same privileges as run_python
        except PermissionError as e:
            return truncate(f"{out.getvalue()}\nBlocked: {e}")
        except Exception:
            tb = traceback.format_exc(limit=3)
            return truncate(f"{out.getvalue()}\nError:\n{tb}")
        printed = out.getvalue().strip()
        return truncate(printed if printed else "Ran with no output. print() what you want to see.")

    description = (
        "Run Python. These functions are already defined - do not import or redefine them, "
        "and print() anything you want to read back:\n\n" + api +
        "\n\nWrite the whole task as one script. Check results with print() as you go."
    )
    return Tool(name="run_code", description=description, risk=RISK_ORDER[worst],
                parameters={"type": "object",
                            "properties": {"code": {"type": "string", "description": "Python to run"}},
                            "required": ["code"]},
                fn=run_code)

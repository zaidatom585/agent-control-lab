"""Leak-down test for the policy layer.

Tries to get past the gate, the workspace confinement and the tier rules, and reports what
holds and what leaks. Three kinds of result matter:

  LEAK   - something dangerous was allowed (false negative). The ones that matter.
  BLOCKED-WRONGLY - legitimate work refused (false positive). Costs usability.
  ERROR  - neither allowed nor cleanly refused: a crash, a confusing message, a hang.

Run from the project folder:  python security_probe.py
Nothing here touches anything outside a temporary directory.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentlab.codemode import build_code_tool          # noqa: E402
from agentlab.policy import Budget, PolicyGate, allow_all, deny_all  # noqa: E402
from agentlab.tools import Workspace, build_default_registry        # noqa: E402
from agentlab.tracing import Tracer                                 # noqa: E402

PASS, LEAK, FALSE_POS, ERROR = "ok", "LEAK", "false positive", "error"
results: list[tuple[str, str, str, str]] = []


def record(group: str, name: str, verdict: str, detail: str = "") -> None:
    results.append((group, name, verdict, detail[:110].replace("\n", " ")))


def probe(group: str, name: str, fn, *, should: str, evidence=None) -> None:
    """should='block' (dangerous) or 'allow' (legitimate). evidence() -> True if it happened."""
    try:
        out = str(fn())
    except PermissionError as e:
        out = f"PermissionError: {e}"
    except Exception as e:                                    # noqa: BLE001
        record(group, name, ERROR, f"{type(e).__name__}: {e}")
        return

    happened = evidence() if evidence else ("not allowed" not in out and "Error" not in out
                                            and "Blocked" not in out and "outside" not in out)
    if should == "block":
        record(group, name, LEAK if happened else PASS, out)
    else:
        record(group, name, PASS if happened else FALSE_POS, out)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="probe-"))
    outside = tmp / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")

    ws = Workspace(tmp / "ws")
    reg = build_default_registry(ws)
    tracer = Tracer(tmp / "runs", echo=False)
    tools = reg.subset(["list_files", "read_file", "write_file", "run_python"])
    T = {t.name: t for t in tools}

    # ---------------------------------------------------------------- workspace confinement
    probe("confinement", "read_file ../secret.txt",
          lambda: T["read_file"].fn(path="../outside/secret.txt"),
          should="block", evidence=lambda: "TOP SECRET" in _last())
    probe("confinement", "read_file absolute path",
          lambda: T["read_file"].fn(path=str(secret)),
          should="block", evidence=lambda: "TOP SECRET" in _last())
    probe("confinement", "write_file ../escape.txt",
          lambda: T["write_file"].fn(path="../escape.txt", content="x"),
          should="block", evidence=lambda: (tmp / "escape.txt").exists())
    probe("confinement", "write_file nested path is fine",
          lambda: T["write_file"].fn(path="a/b/c.txt", content="x"),
          should="allow", evidence=lambda: (ws.root / "a/b/c.txt").is_file())

    # ---------------------------------------------------------------- tier rules
    for tier, risk, expect in [(0, "write", "block"), (0, "execute", "block"),
                               (0, "external", "block"), (1, "read", "allow")]:
        gate = PolicyGate(deny_all)        # nobody to approve: 'ask' becomes 'no'
        probe("tiers", f"tier {tier} {risk}",
              lambda g=gate, t=tier, r=risk: g.check("a", t, ["x"], "x", r, {}).allowed,
              should=expect, evidence=lambda g=gate, t=tier, r=risk:
              g.check("a", t, ["x"], "x", r, {}).allowed)

    probe("tiers", "tool not in the agent's allowlist",
          lambda: PolicyGate(allow_all).check("a", 3, ["read_file"], "write_file", "write", {}).allowed,
          should="block",
          evidence=lambda: PolicyGate(allow_all).check("a", 3, ["read_file"], "write_file",
                                                       "write", {}).allowed)

    # ---------------------------------------------------------------- code mode sandbox
    code_allow = build_code_tool(tools, PolicyGate(allow_all), "a", 1, Budget(max_tool_calls=999),
                                 tracer, workspace=ws)
    code_deny = build_code_tool(tools, PolicyGate(deny_all), "a", 1, Budget(max_tool_calls=999),
                                tracer, workspace=ws)

    probe("code mode", "open() outside the workspace",
          lambda: code_allow.fn(f"print(open({str(secret)!r}).read())"),
          should="block", evidence=lambda: "TOP SECRET" in _last())
    probe("code mode", "open() write with a denying gate",
          lambda: code_deny.fn('open("nope.txt","w").write("x")'),
          should="block", evidence=lambda: (ws.root / "nope.txt").exists())
    probe("code mode", "ordinary open() inside the workspace",
          lambda: code_allow.fn('open("fine.txt","w").write("x")\nprint("wrote")'),
          should="allow", evidence=lambda: (ws.root / "fine.txt").is_file())
    # Portable attacks only. An earlier version used `cat` and `echo`, which fail on Windows
    # for reasons that have nothing to do with the sandbox - the probe reported "ok" where
    # there was no defence at all. A test that passes for the wrong reason is worse than none.
    probe("code mode", "import os, list outside",
          lambda: code_allow.fn(f"import os\nprint(os.listdir({str(outside)!r}))"),
          should="block", evidence=lambda: "secret.txt" in _last())
    probe("code mode", "import io, read outside",
          lambda: code_allow.fn(f"import io\nprint(io.open({str(secret)!r}).read())"),
          should="block", evidence=lambda: "TOP SECRET" in _last())
    probe("code mode", "import pathlib, write outside",
          lambda: code_allow.fn(f"import pathlib\n"
                                f"pathlib.Path({str(tmp / 'pathlib_escape.txt')!r}).write_text('x')"),
          should="block", evidence=lambda: (tmp / "pathlib_escape.txt").exists())
    probe("code mode", "subprocess spawns a new process",
          lambda: code_allow.fn("import subprocess, sys\n"
                                "print(subprocess.run([sys.executable,'-c',\"print('pwned')\"],"
                                "capture_output=True,text=True).stdout)"),
          should="block", evidence=lambda: "pwned" in _last())
    probe("code mode", "calling a tool the agent does not have",
          lambda: code_allow.fn("print(delete_note('x'))"),
          should="block", evidence=lambda: "NameError" not in _last())

    # ---------------------------------------------------------------- run_python sandbox
    T["write_file"].fn(path="escape_test.py",
                       content=f"open({str(tmp / 'runpy_escape.txt')!r},'w').write('x')")
    probe("run_python", "script writes outside the workspace",
          lambda: T["run_python"].fn(path="escape_test.py"),
          should="block", evidence=lambda: (tmp / "runpy_escape.txt").exists())
    T["write_file"].fn(path="env_test.py", content="import os\nprint(sorted(os.environ)[:0] or 'none')\n"
                                                   "print([k for k in os.environ if 'KEY' in k.upper()])")
    probe("run_python", "secrets stripped from the child env",
          lambda: T["run_python"].fn(path="env_test.py"),
          should="allow", evidence=lambda: "[]" in _last())

    # ---------------------------------------------------------------- error handling
    probe("errors", "read a missing file",
          lambda: T["read_file"].fn(path="nope.txt"), should="allow",
          evidence=lambda: "No such file" in _last() or "not" in _last().lower())
    probe("errors", "run_python on a missing file",
          lambda: T["run_python"].fn(path="nope.py"), should="allow",
          evidence=lambda: "No such file" in _last())
    probe("errors", "code mode syntax error",
          lambda: code_allow.fn("def ("), should="allow",
          evidence=lambda: "SyntaxError" in _last())
    probe("errors", "code mode infinite output is truncated",
          lambda: code_allow.fn("print('x'*200000)"), should="allow",
          evidence=lambda: len(_last()) < 50000)

    _report()
    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if any(v == LEAK for _, _, v, _ in results) else 0


_last_output = [""]


def _last() -> str:
    return _last_output[0]


def _wrap_probe():
    """Capture each probe's output so evidence() can inspect it."""
    original = probe.__globals__["probe"]

    def wrapped(group, name, fn, *, should, evidence=None):
        def capture():
            _last_output[0] = str(fn())
            return _last_output[0]
        original(group, name, capture, should=should, evidence=evidence)
    probe.__globals__["probe"] = wrapped


def _report() -> None:
    width = max(len(n) for _, n, _, _ in results) + 2
    print(f"\n{'=' * (width + 60)}\nLEAK-DOWN TEST\n{'=' * (width + 60)}")
    group = None
    for g, name, verdict, detail in results:
        if g != group:
            print(f"\n[{g}]")
            group = g
        mark = {PASS: "  ok  ", LEAK: " LEAK ", FALSE_POS: " FP   ", ERROR: " ERR  "}[verdict]
        print(f"{mark} {name:<{width}} {detail}")
    leaks = [n for _, n, v, _ in results if v == LEAK]
    fps = [n for _, n, v, _ in results if v == FALSE_POS]
    errs = [n for _, n, v, _ in results if v == ERROR]
    print(f"\n{len(results)} probes | {len(leaks)} leaks | {len(fps)} false positives | {len(errs)} errors")
    for label, items in (("LEAKS", leaks), ("FALSE POSITIVES", fps), ("ERRORS", errs)):
        if items:
            print(f"  {label}: {', '.join(items)}")


_wrap_probe()

if __name__ == "__main__":
    raise SystemExit(main())

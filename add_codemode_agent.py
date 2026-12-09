"""Add a [agents.coder_code] block to agents.toml: same tools as coder_local, Code Mode on.

Two agents that differ in one variable, so the eval measures Code Mode and nothing else.
Run from the project folder:   python add_codemode_agent.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

BLOCK = '''
[agents.coder_code]
provider = "ollama"
model = "qwen3:4b"
code_mode = true
tools = ["list_files", "read_file", "write_file", "run_python"]
tier = 1
max_steps = 12
max_tokens = 4096
system = """You are a Python developer. Call run_code immediately with a complete script.
Do not explain your plan first. Do the whole task in one script where you can.
The tool functions are already defined - never import or redefine them.
print() what you need to check, then fix and re-run if something is wrong.
When everything works, reply with one sentence saying what you built."""
'''


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "agents.toml")
    if not path.exists():
        print(f"No {path} here. Run this from the project folder.")
        return 1
    text = path.read_text(encoding="utf-8-sig")
    if "[agents.coder_code]" in text:
        print("[agents.coder_code] is already there - nothing changed.")
        return 0

    marker = "\n[teams."
    cut = text.find(marker)
    new = (text[:cut] + BLOCK + text[cut:]) if cut != -1 else text.rstrip() + "\n" + BLOCK

    shutil.copy2(path, path.with_suffix(".toml.bak"))
    path.write_text(new, encoding="utf-8")

    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib
    with path.open("rb") as fh:
        conf = tomllib.load(fh)
    assert "coder_code" in conf["agents"], "block did not parse"
    print(f"Added [agents.coder_code] to {path} (backup: {path.with_suffix('.toml.bak').name})")
    print(f"  agents: {len(conf['agents'])}, teams: {len(conf.get('teams', {}))}")
    print("\nCompare them:")
    print(r"  python -m agentlab --approve-tools eval evals\coder_tasks.jsonl --as-agent coder_local")
    print(r"  python -m agentlab --approve-tools eval evals\coder_tasks.jsonl --as-agent coder_code")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Replace the [agents.coder_local] block in agents.toml. Keeps a .bak copy.

Run from the project folder:   python patch_coder_local.py
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

NEW_BLOCK = '''[agents.coder_local]
provider = "ollama"
model = "qwen3:4b"
tools = ["list_files", "read_file", "write_file", "run_python"]
tier = 1
max_steps = 12
max_tokens = 768
system = """You are a Python developer. Call a tool immediately - do not explain your plan,
do not discuss how to format arguments, do not write the tool call as text.
One tool per turn. After write_file, call run_python to check it works.
Standard library only. When a task repeats an action many times, write one script with a loop.
Only once everything runs, reply with one sentence saying what you built."""
'''


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "agents.toml")
    if not path.exists():
        print(f"No {path} here. Run this from the project folder (where agents.toml lives).")
        return 1

    text = path.read_text(encoding="utf-8")
    start = text.find("[agents.coder_local]")
    if start == -1:
        print("No [agents.coder_local] section found - nothing changed.")
        return 1

    # The section runs until the next table header at the start of a line.
    nxt = re.search(r"^\[", text[start + 1:], flags=re.MULTILINE)
    end = start + 1 + nxt.start() if nxt else len(text)

    shutil.copy2(path, path.with_suffix(".toml.bak"))
    path.write_text(text[:start] + NEW_BLOCK + "\n" + text[end:], encoding="utf-8")

    # Prove it still parses, and that nothing else moved.
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib
    with path.open("rb") as fh:
        conf = tomllib.load(fh)
    agent = conf["agents"]["coder_local"]
    print(f"Updated {path} (backup: {path.with_suffix('.toml.bak').name})")
    print(f"  provider={agent['provider']}  model={agent['model']}  max_tokens={agent['max_tokens']}")
    print(f"  agents still defined: {len(conf.get('agents', {}))}, teams: {len(conf.get('teams', {}))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

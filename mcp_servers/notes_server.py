"""A small MCP server: a notes store that any MCP client (AgentLab, Claude Desktop, ...) can use.

Run by AgentLab automatically (see [mcp_servers.notes] in agents.toml). To try it on its own:
    python mcp_servers/notes_server.py      (it then waits for an MCP client on stdin/stdout)

Each @app.tool() function becomes a tool. MCP reads the function name, the type hints and the
docstring to build the tool's name, input schema and description, which is what the model sees.
So write docstrings for the model: say what the tool does and when to use it.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer

NOTES_FILE = Path(os.environ.get("NOTES_FILE", "notes_db.json"))

app = MCPServer("notes", instructions="A simple notes store. Use it to save and find short notes.")


def _load() -> dict[str, dict]:
    if NOTES_FILE.exists():
        return json.loads(NOTES_FILE.read_text(encoding="utf-8"))
    return {}


def _save(notes: dict[str, dict]) -> None:
    NOTES_FILE.parent.mkdir(parents=True, exist_ok=True)
    NOTES_FILE.write_text(json.dumps(notes, indent=2, ensure_ascii=False), encoding="utf-8")


@app.tool()
def add_note(title: str, text: str, tags: str = "") -> str:
    """Save a note under a short title (overwrites a note with the same title).
    tags: optional comma-separated words, e.g. "aws,glue"."""
    notes = _load()
    notes[title] = {"text": text, "tags": [t.strip() for t in tags.split(",") if t.strip()],
                    "updated": datetime.now().isoformat(timespec="seconds")}
    _save(notes)
    return f"Saved note '{title}' ({len(text)} chars). Total notes: {len(notes)}"


@app.tool()
def list_notes() -> str:
    """List all note titles with their tags. Use this first to see what exists."""
    notes = _load()
    if not notes:
        return "No notes yet."
    return "\n".join(f"- {t}  [{', '.join(n['tags'])}]" for t, n in sorted(notes.items()))


@app.tool()
def read_note(title: str) -> str:
    """Return the full text of one note by its exact title, with its tags and last update time."""
    note = _load().get(title)
    if not note:
        return f"No note titled '{title}'. Use list_notes to see titles."
    return f"Title: {title}\nTags: {', '.join(note['tags']) or 'none'}\nUpdated: {note['updated']}\n\n{note['text']}"


@app.tool()
def search_notes(query: str) -> str:
    """Find notes whose title, text or tags contain the query (case-insensitive)."""
    q = query.lower()
    hits = [t for t, n in _load().items()
            if q in t.lower() or q in n["text"].lower() or any(q in tag.lower() for tag in n["tags"])]
    return "\n".join(f"- {t}" for t in sorted(hits)) or f"No notes match '{query}'."


@app.tool()
def delete_note(title: str) -> str:
    """Delete one note by its exact title. Use list_notes first if unsure of the title."""
    notes = _load()
    if title not in notes:
        return f"No note titled '{title}'. Use list_notes to see titles."
    del notes[title]
    _save(notes)
    return f"Deleted note '{title}'. Notes left: {len(notes)}"


if __name__ == "__main__":
    app.run()  # stdio transport: talks to the client over stdin/stdout

"""Ask each configured provider which models it offers, and check the key works.

OpenAI-compatible endpoints all expose /v1/models, so one call per provider confirms three
things at once: the key is valid, the endpoint is reachable, and what the model IDs are -
which move more often than the docs do.

    python list_models.py                 # every provider with a key in .env
    python list_models.py groq            # just one
    python list_models.py --toml          # print [prices] rows ready to paste

Prints no keys. Run from the project folder so it finds .env.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentlab.lab import load_dotenv            # noqa: E402
from agentlab.providers import PRESETS          # noqa: E402

import os                                        # noqa: E402


def models_for(name: str) -> tuple[str, list[str]]:
    cfg = PRESETS[name]
    key = os.environ.get(cfg["api_key_env"])
    if not key:
        return f"no {cfg['api_key_env']} in .env", []
    try:
        import openai
    except ImportError:
        return "pip install openai", []
    try:
        client = openai.OpenAI(api_key=key, base_url=cfg.get("base_url"))
        return "ok", sorted(m.id for m in client.models.list().data)
    except Exception as e:                        # noqa: BLE001
        return f"{type(e).__name__}: {str(e)[:120]}", []


def main() -> int:
    load_dotenv()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    as_toml = "--toml" in sys.argv
    names = args or [n for n in PRESETS if os.environ.get(PRESETS[n]["api_key_env"])]
    if not names:
        print("No provider keys found in .env. Expected one of: "
              + ", ".join(p["api_key_env"] for p in PRESETS.values()))
        return 1

    for name in names:
        status, models = models_for(name)
        print(f"\n=== {name} === {status}")
        if not models:
            continue
        print(f"{len(models)} models")
        for m in models[:40]:
            print(f"  {m}")
        if len(models) > 40:
            print(f"  ... and {len(models) - 40} more")
        if as_toml:
            print("\n# paste under [prices] in agents.toml - [input, output] per million tokens")
            for m in models[:40]:
                print(f'"{m}" = [0.0, 0.0]')
    print("\nA key that works here is a key that works in a run. Prices are per million tokens;\n"
          "0.0 is correct for a free tier, and wrong the moment you start paying.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

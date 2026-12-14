import pathlib, sys
p = pathlib.Path("agentlab/providers.py")
s = p.read_text(encoding="utf-8")
if "models.github.ai" in s:
    print("already patched"); sys.exit(0)

anchor = '''    "groq": {"api_key_env": "GROQ_API_KEY",
             "base_url": "https://api.groq.com/openai/v1"},'''
if s.count(anchor) != 1:
    print(f"FAILED: found {s.count(anchor)} copies of the groq preset, expected 1"); sys.exit(1)

addition = anchor + '''
    # GitHub Models: OpenAI-compatible, authenticated with a fine-grained PAT (models:read).
    # Widest free catalogue of the lot, but 8K tokens in / 4K out per request and concurrency
    # 2 - fine for the eval suites, too small for the context-ceiling experiments.
    "github": {"api_key_env": "GITHUB_MODELS_TOKEN",
               "base_url": "https://models.github.ai/inference"},'''
p.write_text(s.replace(anchor, addition), encoding="utf-8")
print("patched providers.py")

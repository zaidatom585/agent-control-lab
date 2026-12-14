import pathlib, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
for line in ('provider = "groq"\n', 'model = "openai/gpt-oss-120b"\n'):
    s = s.replace(line, "", 1)
p.write_text(s, encoding="utf-8")
v = tomllib.loads(p.read_text(encoding="utf-8-sig"))["agents"]["verifier_strict"]
print("provider now:", v.get("provider", "(from defaults = gemini)"))

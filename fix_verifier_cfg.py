import pathlib, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
for line in ('provider = "groq"\n', 'model = "openai/gpt-oss-120b"\n'):
    s = s.replace(line, "", 1)
if "max_seconds = 900" not in s:
    s = s.replace("[agents.verifier_strict]", "[agents.verifier_strict]\nmax_seconds = 900", 1)
p.write_text(s, encoding="utf-8")
v = tomllib.loads(p.read_text(encoding="utf-8-sig"))["agents"]["verifier_strict"]
print("provider:", v.get("provider", "(defaults = gemini)"), "| max_seconds:", v.get("max_seconds"))

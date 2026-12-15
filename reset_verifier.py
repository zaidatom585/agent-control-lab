import pathlib, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
for line in ('provider = "nvidia"\n', 'model = "minimaxai/minimax-m3.1-flash"\n',
             'provider = "groq"\n', 'model = "openai/gpt-oss-20b"\n', "code_mode = true\n"):
    s = s.replace(line, "", 1)
p.write_text(s, encoding="utf-8")
d = tomllib.loads(p.read_text(encoding="utf-8-sig"))
v = d["agents"]["verifier_strict"]
print("verifier:", {k: v.get(k) for k in ("provider", "model", "code_mode", "max_seconds", "max_steps")})
print("defaults:", {k: d["defaults"].get(k) for k in ("provider", "model")})
print("retry:   ", d.get("retry"))

import pathlib, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
s = s.replace("max_tool_calls = 40\n", "", 1)
p.write_text(s, encoding="utf-8")
v = tomllib.loads(p.read_text(encoding="utf-8-sig"))["agents"]["verifier_strict"]
print({k: v.get(k) for k in ("code_mode", "max_steps", "max_tool_calls", "max_seconds")})

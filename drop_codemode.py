import pathlib, re, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
s2 = re.sub(r"(?m)^[ \t]*code_mode[ \t]*=[ \t]*true[ \t]*\r?\n", "", s)
print("lines removed:", len(s.splitlines()) - len(s2.splitlines()))
p.write_text(s2, encoding="utf-8")
v = tomllib.loads(p.read_text(encoding="utf-8-sig"))["agents"]["verifier_strict"]
print("verifier:", {k: v.get(k) for k in ("provider", "model", "code_mode", "max_seconds", "max_steps")})

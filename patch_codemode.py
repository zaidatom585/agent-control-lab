import pathlib, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
if not tomllib.loads(s)["agents"]["verifier_strict"].get("code_mode"):
    s = s.replace("[agents.verifier_strict]", "[agents.verifier_strict]\ncode_mode = true", 1)
    p.write_text(s, encoding="utf-8")
v = tomllib.loads(p.read_text(encoding="utf-8-sig"))["agents"]["verifier_strict"]
print("code_mode:", v.get("code_mode"), "| max_seconds:", v.get("max_seconds"))

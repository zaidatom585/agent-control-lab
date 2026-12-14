import pathlib, sys, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
if 'provider = "groq"' in s:
    print("already set"); sys.exit(0)

header = "[agents.verifier_strict]"
if s.count(header) != 1:
    print(f"FAILED: found {s.count(header)} copies of {header}"); sys.exit(1)

s = s.replace(header, header + '\nprovider = "groq"\nmodel = "openai/gpt-oss-120b"')
p.write_text(s, encoding="utf-8")

d = tomllib.loads(p.read_text(encoding="utf-8-sig"))
v = d["agents"]["verifier_strict"]
print("verifier provider:", v.get("provider"), "|", v.get("model"))
print("priced:", "openai/gpt-oss-120b" in d.get("prices", {}))

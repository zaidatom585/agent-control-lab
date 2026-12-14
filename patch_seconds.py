import pathlib, sys, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
if "max_seconds = 900" in s:
    print("already set"); sys.exit(0)
header = "[agents.verifier_strict]"
if s.count(header) != 1:
    print(f"FAILED: {s.count(header)} copies of {header}"); sys.exit(1)
p.write_text(s.replace(header, header + "\nmax_seconds = 900"), encoding="utf-8")
print("max_seconds:", tomllib.loads(p.read_text(encoding="utf-8-sig"))["agents"]["verifier_strict"]["max_seconds"])

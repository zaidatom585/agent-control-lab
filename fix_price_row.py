import pathlib, sys, tomllib
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
row = '"openai/gpt-4.1-mini" = [0.0, 0.0]'

lines = [l for l in s.splitlines() if l.strip() != row]
out, placed = [], False
for l in lines:
    out.append(l)
    if l.strip() == "[prices]" and not placed:
        out.append(row)
        placed = True
if not placed:
    print("FAILED: no [prices] table found"); sys.exit(1)

p.write_text("\n".join(out) + "\n", encoding="utf-8")
d = tomllib.loads(p.read_text(encoding="utf-8-sig"))
print("in prices:", "openai/gpt-4.1-mini" in d["prices"])
print("junk on verifier:", "openai/gpt-4.1-mini" in d["agents"].get("verifier_strict", {}))

import pathlib, sys
p = pathlib.Path("agents.toml")
s = p.read_text(encoding="utf-8-sig")
if "read your own evidence back" in s:
    print("already patched"); sys.exit(0)

anchor = "PHASE 3 - VERDICT."
if s.count(anchor) != 1:
    print(f"FAILED: found {s.count(anchor)} copies of the anchor, expected 1"); sys.exit(1)

rule = """A claim is REFUTED if any specific detail in it is false, even when the general
description is right. If a claim names items - functions, commands, patterns, counts - and the
file contains different ones, that is REFUTED, not SUPPORTED. Before writing SUPPORTED, read
your own evidence back and check it actually says what the claim says. If your evidence lists
different names than the claim, the status is REFUTED.

"""
s = s.replace(anchor, rule + anchor)
p.write_text(s, encoding="utf-8")
print("patched agents.toml")

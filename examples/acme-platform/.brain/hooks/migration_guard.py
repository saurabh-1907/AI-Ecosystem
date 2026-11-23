#!/usr/bin/env python3
"""Canonical brain hook: after any edit to a SQL migration, run the checker and
feed problems back to the model. Reads the canonical event on stdin and prints
a canonical decision - the runtime translates it for each harness."""
import json
import subprocess
import sys

event = json.load(sys.stdin)
paths = [p for p in (event.get("tool") or {}).get("paths", []) if p.endswith(".sql") and "migrations/" in p]
problems = []
for p in paths:
    proc = subprocess.run([sys.executable, ".brain/skills/db-migration/scripts/check_migration.py", p], capture_output=True, text=True)
    if proc.returncode:
        problems.append(proc.stdout.strip())
if problems:
    print(json.dumps({"decision": "allow", "context": "Migration check found issues - fix before continuing:\n" + "\n".join(problems)}))

#!/usr/bin/env python3
"""Flag destructive or locking statements in a SQL migration."""
import re
import sys

RULES = [
    (r"\bDROP\s+(TABLE|COLUMN)\b", "destructive DROP: do this in a separate contract release"),
    (r"\bALTER\s+TABLE\b.*\bSET\s+NOT\s+NULL\b", "SET NOT NULL scans the table; add a CHECK constraint NOT VALID first"),
    (r"\bCREATE\s+(UNIQUE\s+)?INDEX\b(?!\s+CONCURRENTLY)", "index without CONCURRENTLY locks writes"),
    (r"\bRENAME\s+(COLUMN|TO)\b", "rename breaks running code: add new, backfill, switch, drop"),
]

def main(path: str) -> int:
    sql = open(path, encoding="utf-8").read()
    problems = [msg for pat, msg in RULES if re.search(pat, sql, re.I | re.S)]
    for p in problems:
        print(f"{path}: {p}")
    return 1 if problems else 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))

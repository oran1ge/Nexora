#!/usr/bin/env bash
set -euo pipefail

unit=nexora-ict-demo
base=http://127.0.0.1:8765
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

systemctl is-active "$unit"
curl --fail --silent --show-error --retry 8 --retry-connrefused --retry-delay 1 \
    "$base/" -o "$scratch/index.html"
grep -q 'id="root"' "$scratch/index.html"
printf '%s\n' 'PASS UI entry returned built Nexora page (HTTP 200)'
curl --fail --silent --show-error "$base/api/workspace?project_id=workboard-demo" -o "$scratch/workspace.json"
python3 - "$scratch/workspace.json" <<'PY'
from collections import Counter
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    workspace = json.load(source)
assert workspace["project"]["id"] == "workboard-demo"
plan = next(
    item for item in workspace["plans"] if item["session_id"] == "workboard-demo-orchestrator"
)
counts = Counter(item["status"] for item in plan["items"])
assert counts == {"pending": 1, "in_progress": 1, "blocked": 1, "completed": 1, "cancelled": 1}
blocked = next(item for item in plan["items"] if item["status"] == "blocked")
handoff = next(item for item in workspace["handoffs"] if item["todo_id"] == blocked["id"])
assert handoff["status"] == "failed" and handoff["error"]
print("PASS workboard API returned 5 notes, 1 blocked note, and its linked failed handoff")
PY
systemctl show "$unit" -p ActiveState -p MainPID -p ExecMainStartTimestamp

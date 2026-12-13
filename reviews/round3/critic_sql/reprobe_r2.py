import sys, json
sys.path.insert(0, "/root/rounds/r3/critic_sql")
from harness import run
for pid, d, sql, verdict in json.load(open("/root/rounds/r3/critic_sql/r2_probes.json")):
    print(run(pid, d, sql, f"r2 verdict={verdict}", show=500), end="")

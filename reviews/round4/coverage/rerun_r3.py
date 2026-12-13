import sys, json, re, ast
sys.path.insert(0, "/root/rounds/r4/coverage")
import h4
def load_P(path):
    src = open(path).read()
    m = re.search(r"^P = \[", src, re.M)
    end = src.index("\n]", m.start())
    return ast.literal_eval(src[m.start()+4:end+2])
sets = {"new106": load_P("/root/rounds/r3/critic_sql/probes_new.py"),
        "fixed29": load_P("/root/rounds/r3/critic_sql/probes_fixed.py"),
        "r2": [tuple(x[:3]) for x in json.load(open("/root/rounds/r3/critic_sql/r2_probes.json"))]}
allres = {}
for name, P in sets.items():
    out = open(f"out_{name}.txt", "w"); res = []
    for p in P:
        pid, d, sql = p[0], p[1], p[2]
        try: line, r = h4.run(pid, d, sql)
        except Exception as e: line, r = f"== {pid} CRASH {e}\n", {"id": pid, "status": "crash"}
        out.write(line); res.append(r)
    allres[name] = res
    def cls(r):
        if r.get("status"): return r["status"]
        if r["misfits"]: return "misfit"
        if r["other"]: return "gap"
        if r["oos"] and not r["rt"].startswith(("same","DIFF")): return "oos"
        return "clean"
    import collections
    c = collections.Counter(cls(r) for r in res)
    rt = collections.Counter(r.get("rt","-")[:4] for r in res)
    fa = sum(1 for r in res if r.get("faith"))
    print(name, len(res), dict(c), dict(rt), "faith_flags", fa)
json.dump(allres, open("rerun_r3.json", "w"), indent=0)

import sys, json, pathlib
sys.path.insert(0, "/root/rounds/r4/coverage"); import h4
tp = h4.tp
for name, step in [("stress", 1), ("corpus", 1)]:
    r = tp.run(pathlib.Path(f"/root/corpus/out/{name}.json"), step=step, round_trip=True)
    print(name, json.dumps({k: r[k] for k in ("items","status","faithfulness","seconds")})[:900])
    print("  codes", list(r["codes"].items())[:25])

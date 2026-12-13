import sys, json, random, re, collections
sys.path.insert(0, "/root/rounds/r3/critic_sql"); sys.path.insert(0, "/root/rounds/r3/canonical-model")
from render_v3 import R, Unsupported, norm_sql, norm2 as _norm_tree, tree_diff
from canonical_model.parse_sql import parse_detailed
from canonical_model import sql as S
import sqlglot
def hf(sql):
    l = sql.split("\n")
    while l and re.match(r"\s*#\s*[\w-]+\s*:", l[0]): l.pop(0)
    return "\n".join(l)
random.seed(7)
out = {}
for name, n in [(a, int(b)) for a, b in zip(sys.argv[1::2], sys.argv[2::2])] or [("corpus", 300), ("stress", 100)]:
    items = {i["id"]: i for i in json.load(open(f"/root/corpus/out/{name}.json"))}
    per = json.load(open(f"/root/rounds/r3/critic_sql/per_{name}.json"))
    clean = [p[0] for p in per if p[1] == "clean"]
    random.shuffle(clean)
    stats = collections.Counter(); unsup = collections.Counter(); diffs = []
    for iid in clean:
        if stats["tested"] + stats["unsupported"] + stats["renderer_bug"] + stats["render_unparseable"] >= n: break
        it = items[iid]; d = it["dialect"]; sql = hf(it["sql"])
        o = parse_detailed(sql, d)
        stmts = [s for s in o.statements if not isinstance(s, S.OtherStatement)]
        if not stmts or o.expressions: continue
        if len(stmts) != 1 or len(o.pairs) != 1 if hasattr(o,'pairs') else False:
            pass
        try:
            r = R(d); txt = "; ".join(r.stmt(s) for s in stmts)
        except Unsupported as e:
            stats["unsupported"] += 1; unsup[str(e)] += 1; continue
        except Exception as e:
            stats["renderer_bug"] += 1; unsup["BUG "+type(e).__name__+" "+str(e)[:60]] += 1; continue
        try:
            orig = [_norm_tree(t) for t in sqlglot.parse(sql, read=d) if t is not None]
            back = [_norm_tree(t) for t in sqlglot.parse(txt, read=d) if t is not None]
        except Exception as e:
            stats["render_unparseable"] += 1; diffs.append((iid, d, "UNPARSEABLE " + str(e)[:80], txt[:300])); continue
        o_s = [t.sql(dialect=d, normalize=True) for t in orig]; b_s = [t.sql(dialect=d, normalize=True) for t in back]
        if orig == back: stats["identical_tree"] += 1
        elif o_s == b_s: stats["identical_text"] += 1
        else:
            td = next((tree_diff(x, y) for x, y in zip(orig, back) if tree_diff(x, y)), ("n", "count"))
            if td is None: stats["identical_tree"] += 1
            else:
                stats["differs"] += 1; diffs.append((iid, d, td, " | ".join(o_s)[:300], " | ".join(b_s)[:300]))
        stats["tested"] += 1
    out[name] = dict(stats=dict(stats), unsupported=dict(unsup), diffs=diffs)
    print(name, dict(stats), dict(unsup.most_common(12)))
json.dump(out, open("/root/rounds/r3/critic_sql/roundtrip%s.json" % ("_full" if len(sys.argv) > 1 else ""), "w"), indent=1)

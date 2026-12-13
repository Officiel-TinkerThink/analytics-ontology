import sys, json, collections
sys.argv=[sys.argv[0]]
import importlib.util
spec=importlib.util.spec_from_file_location("ig","/root/rounds/r1/tester/instgraph.py"); ig=importlib.util.module_from_spec(spec); spec.loader.exec_module(ig)
import sqlglot
tests=[("t1","select a.x, sum(b.y) as s from a, b where a.k=b.k and a.z>1 group by a.x having sum(b.y)>2 order by s desc limit 10",None),
("t2","with c as (select x from t) select * from c join (select y from u) d on c.x=d.y where exists (select 1 from v where v.x=c.x)",None),
("t3","select case x when 1 then 'a' end, rank() over (partition by g order by h) from t where not flag",None),
("TPC-H_1",None,None)]
items={i['id']:i for i in json.load(open('/root/corpus/out/corpus.json'))}
for tid,sql,d in tests:
    it = items[tid] if sql is None else {"id":tid,"source":"x","dialect":d,"sql":sql}
    dec=ig.Decomposer(it); dec.run(sqlglot.parse_one(it['sql'],read=it['dialect']))
    g=dec.g; ch=ig.check(g)
    print(tid, collections.Counter(o['cls'] for o in g.objs.values()))
    print(' mis', collections.Counter(m['kind'] for m in g.mis))
    print(' chk', collections.Counter(k for k,_,_ in ch))
    print(' rules', [r['rule'] for r in g.rules])

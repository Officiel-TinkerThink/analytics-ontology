import json, sys, collections
import sqlglot, sqlglot.expressions as e
c=json.load(open('/root/corpus/out/corpus.json'))+json.load(open('/root/corpus/out/stress.json'))
roots=collections.Counter(); fails=collections.Counter(); nodes=collections.Counter()
for it in c:
    try: p=sqlglot.parse_one(it['sql'], read=it['dialect'])
    except Exception as ex: fails[it['source']]+=1; continue
    roots[(it['source'],type(p).__name__)]+=1
    if it['source'] in('metricflow','tpcds','tpch'):
        for n in p.walk(): nodes[type(n).__name__]+=1
for k,v in sorted(roots.items()): print(k,v)
print('fails',fails)
print(nodes.most_common(120))

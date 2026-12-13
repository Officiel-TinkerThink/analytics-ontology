import sys, copy, yaml, pathlib
sys.path.insert(0,'/root/rounds/r3/canonical-model')
from canonical_model import Catalog, load_document
B=yaml.safe_load(pathlib.Path('/root/rounds/r3/canonical-model/examples/knowledge.yaml').read_text())
def run(name, mut):
    d=copy.deepcopy(B)
    try:
        mut(d); f=Catalog(load_document(yaml.safe_dump(d,sort_keys=False))).check_all()
        print('##',name,'findings',len(f)); [print('   ',str(getattr(x,'message',x))[:160]) for x in f[:6]]
    except Exception as e: print('##',name,'ERROR',str(e).replace('\n',' | ')[:300])
run('baseline', lambda d:None)
run('same synonym on two terms', lambda d: d['glossary'][1].setdefault('synonyms',[]).append('net revenue'))
run('default alias not a candidate', lambda d: d['disambiguation_rules'][0].update(default='list'))
run('phrase in two rules', lambda d: d['disambiguation_rules'][1]['phrases'].append('sales'))
run('term abbreviation equals another term synonym', lambda d: d['glossary'][1]['abbreviations'].append('NS'))
run('broader cycle', lambda d: d['glossary'][0].update(broader=['gt_net_sales']))
def dep(d):
    d['glossary'][2]['stewardship']['lifecycle']={'status':'retired'}
run('certified binding to retired term?', dep)

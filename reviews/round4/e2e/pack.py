import sys, json
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / 'canonical-model'))
from canonical_model import knowledge as K, semantic, physical, dimensional, engineering, governance, stewardship, core, types, sql, document, versioning, analysis
mods=[semantic, physical, dimensional, engineering, core, document, versioning, analysis, types]
pack=K.guidance_pack(modules=mods)
json.dump(pack, open('pack.json','w'), indent=1, default=str)
open('pack.md','w').write(K.render_guidance_markdown(pack))
cl=pack['classes']
print(len(cl), 'classes;', sum(1 for c in cl if c['guidance']), 'with class guidance')
nf=sum(len(c['fields']) for c in cl); ng=sum(1 for c in cl for f in c['fields'] if f.get('guidance')); nd=sum(1 for c in cl for f in c['fields'] if f.get('description'))
print(nf,'fields', ng,'field guidance', nd,'described')
from collections import Counter
bym=Counter(); bymg=Counter()
import importlib
for c in cl:
    for m in [semantic, physical, dimensional, engineering, governance, stewardship, K, core, document, versioning, analysis, types]:
        if hasattr(m, c['class']) and getattr(m,c['class']).__module__==m.__name__:
            bym[m.__name__]+=1; bymg[m.__name__]+= bool(c['guidance'])
print(bym); print(bymg)
s=json.load(open(pathlib.Path(__file__).resolve().parents[3] / 'canonical-model' / 'canonical-model.schema.json'))
print('schema x-ai-guidance defs', sum(1 for d in s.get('$defs',{}).values() if 'x-ai-guidance' in d), 'of', len(s.get('$defs',{})))
print('field x-ai-guidance', json.dumps(s).count('"x-ai-guidance"'))

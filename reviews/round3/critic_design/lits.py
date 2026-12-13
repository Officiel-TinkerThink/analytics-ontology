import sys, inspect, importlib, typing
sys.path.insert(0, '/root/rounds/r3/canonical-model')
from pydantic import BaseModel
mods = "core stewardship types formats engines sql functions physical dimensional engineering semantic governance knowledge document".split()
lits=[]; strs=[]
for m in mods:
    mod=importlib.import_module('canonical_model.'+m)
    for n,c in vars(mod).items():
        if isinstance(c,type) and issubclass(c,BaseModel) and c.__module__==mod.__name__:
            for f,fi in c.__annotations__.items() if False else c.model_fields.items():
                if f not in c.__dict__.get('__annotations__',{}): continue
                a=fi.annotation; args=typing.get_args(a)
                cand=[a]+list(args)
                if f!='kind' and any(typing.get_origin(x) is typing.Literal and len(typing.get_args(x))>1 for x in cand):
                    lits.append(f"{m}.{n}.{f}")
                if a in (str, typing.Optional[str]) and any(k in f for k in ('engine','zone','timezone','database','schema','data_source','compute','tier','field','currency','unit','owner','team','layer','dialect','format')):
                    strs.append(f"{m}.{n}.{f}")
print(len(lits)); print(lits)
print(len(strs)); print(strs)

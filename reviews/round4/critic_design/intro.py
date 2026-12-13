import sys, inspect, importlib, enum, typing, json, collections
sys.path.insert(0, sys.argv[1])
from pydantic import BaseModel
mods = "core types formats engines functions sql analysis physical stewardship governance semantic dimensional engineering knowledge document facade".split()
classes = {}
for m in mods:
    M = importlib.import_module("canonical_model."+m)
    for n, c in vars(M).items():
        if inspect.isclass(c) and c.__module__ == M.__name__:
            classes[f"{m}.{n}"] = c
models = {k:c for k,c in classes.items() if issubclass(c, BaseModel)}
enums = {k:c for k,c in classes.items() if issubclass(c, enum.Enum)}
from canonical_model.core import enum_policy
print("models", len(models), "enums", len(enums))
und = [k for k,c in enums.items() if enum_policy(c) is None]
print("undeclared enums", und)
# open enums: have other? native sibling?
from canonical_model.core import EnumPolicy
openE = [c for c in enums.values() if enum_policy(c)==EnumPolicy.open] if hasattr(EnumPolicy,'open') else []
print("policy members", list(EnumPolicy))
noother=[c.__name__ for c in enums.values() if str(enum_policy(c)).endswith('open') and 'other' not in c.__members__]
print("open w/o other", noother)
# open enum fields lacking native sibling
miss=[]
for k,c in models.items():
    for fn, f in c.model_fields.items():
        ann = f.annotation
        args = typing.get_args(ann) or (ann,)
        flat=[]
        def walk(a):
            if typing.get_args(a):
                for x in typing.get_args(a): walk(x)
            else: flat.append(a)
        walk(ann)
        for a in flat:
            if inspect.isclass(a) and issubclass(a, enum.Enum) and str(enum_policy(a)).endswith('open'):
                if fn+"_native" not in c.model_fields:
                    miss.append(f"{k}.{fn}:{a.__name__}")
print("open enum fields w/o _native sibling", len(miss), miss[:40])
# literal choice fields with other
lit=[]
for k,c in models.items():
    for fn,f in c.model_fields.items():
        if fn=='kind': continue
        def walk(a, out):
            if typing.get_origin(a) is typing.Literal: out.append(a)
            for x in typing.get_args(a):
                if not isinstance(x,str): walk(x,out)
        o=[]; walk(f.annotation,o)
        for L in o:
            vals=typing.get_args(L)
            if len(vals)>1: lit.append((k,fn,vals))
print("multi-valued Literal fields", len(lit))
for x in lit[:80]: print("  ",x)

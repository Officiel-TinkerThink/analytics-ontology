import sys, inspect, importlib, collections
sys.path.insert(0, '/root/rounds/r3/canonical-model')
from pydantic import BaseModel
mods = "core stewardship types formats engines sql functions physical dimensional engineering semantic governance knowledge document versioning facade analysis".split()
classes = {}
for m in mods:
    mod = importlib.import_module('canonical_model.'+m)
    for n, c in vars(mod).items():
        if inspect.isclass(c) and c.__module__ == mod.__name__:
            classes[c] = m
edges = collections.defaultdict(list)
for c, m in classes.items():
    for b in c.__bases__:
        if b in classes or (issubclass(b, BaseModel) and b is not BaseModel):
            edges[(classes.get(b,'?'), b.__name__)].append(f"{m}.{c.__name__}")
for (bm,bn), subs in sorted(edges.items()):
    print(f"{bm}.{bn} <- {len(subs)}: {', '.join(subs)}")
print(len(classes))

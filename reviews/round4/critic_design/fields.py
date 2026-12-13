import sys, inspect, importlib, re
sys.path.insert(0, "/root/rounds/r4/canonical-model")
from pydantic import BaseModel
mods = "core types formats engines functions sql analysis physical stewardship governance semantic dimensional engineering knowledge document facade".split()
pat = re.compile(sys.argv[1])
seen=set()
for m in mods:
    M = importlib.import_module("canonical_model."+m)
    for n, c in vars(M).items():
        if inspect.isclass(c) and issubclass(c, BaseModel) and c.__module__==M.__name__:
            for fn, f in c.model_fields.items():
                if pat.search(fn) and (fn in c.__annotations__ if hasattr(c,'__annotations__') else True):
                    print(f"{m}.{n}.{fn}: {f.annotation}".replace("typing.",""))

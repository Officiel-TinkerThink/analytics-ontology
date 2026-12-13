import sys, importlib
sys.path.insert(0, '/root/rounds/r3/canonical-model')
from canonical_model import core
mods = "core stewardship types formats engines sql functions physical dimensional engineering semantic governance knowledge document".split()
cls=[]
for m in mods:
    mod=importlib.import_module('canonical_model.'+m)
    cls += [c for c in vars(mod).values() if isinstance(c,type) and c.__module__==mod.__name__]
reg = core.role_registry(cls) if hasattr(core,'role_registry') else None
for r in sys.argv[1:]:
    print(r, '->', sorted(reg.get(r, ())) if reg else None)

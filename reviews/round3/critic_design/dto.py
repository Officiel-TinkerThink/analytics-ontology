import sys, dataclasses, inspect, typing
sys.path.insert(0, '/root/rounds/r3/canonical-model')
from canonical_model import facade
for n, c in vars(facade).items():
    if dataclasses.is_dataclass(c) and isinstance(c, type):
        p = c.__dataclass_params__
        fs = [(f.name, str(f.type)) for f in dataclasses.fields(c)]
        print(n, "frozen" if p.frozen else "MUTABLE", "kw" if getattr(p,'kw_only',False) else "pos", fs)
cat = facade.Catalog
pub = [m for m in dir(cat) if not m.startswith('_')]
print(pub)
for m in pub:
    f = getattr(cat, m)
    if callable(f):
        try: print(m, inspect.signature(f))
        except Exception: pass

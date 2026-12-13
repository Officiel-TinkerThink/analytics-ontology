import sys, inspect, importlib; sys.path.insert(0, "/root/rounds/r4/canonical-model")
from pydantic import BaseModel
mods = "core types formats engines functions physical stewardship governance semantic dimensional engineering knowledge document".split()
skip={"BaseModel","CamBase","ValueObject","ModelElement","NamedElement","Generic","object","LocallyNamed","Versioned","_Value"}
for m in mods:
    M = importlib.import_module("canonical_model."+m)
    for n, c in vars(M).items():
        if inspect.isclass(c) and issubclass(c, BaseModel) and c.__module__==M.__name__:
            bases=[b.__name__ for b in c.__mro__[1:] if b.__name__ not in skip and issubclass(b,BaseModel) or (b.__name__ in ("Stewarded",))]
            bases=[b for b in bases if b not in skip]
            roles=getattr(c,"cam_roles",None)
            if bases: print(f"{m}.{n}: {' < '.join(bases)}  roles={sorted(roles) if roles else ''}")

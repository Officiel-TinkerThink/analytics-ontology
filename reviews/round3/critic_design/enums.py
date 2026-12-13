import sys, inspect, importlib, enum
sys.path.insert(0, '/root/rounds/r3/canonical-model')
mods = "core stewardship types formats engines sql functions physical dimensional engineering semantic governance knowledge document versioning facade analysis".split()
und=[]; tot=0
for m in mods:
    mod = importlib.import_module('canonical_model.'+m)
    for n, c in vars(mod).items():
        if inspect.isclass(c) and issubclass(c, enum.Enum) and c.__module__==mod.__name__:
            tot+=1
            attrs=[a for a in dir(c) if 'open' in a.lower() or 'closed' in a.lower() or a.startswith('__cam')]
            flag = c.__dict__.get("__cam_policy__")
            if flag is None and False:
                # try other marker
                marks={k:v for k,v in c.__dict__.items() if 'open' in k.lower() or 'closed' in k.lower()}
                if not marks: und.append(f"{m}.{n}")
print(tot, len(und)); print(und)
und=[]
for m in mods:
    mod = importlib.import_module('canonical_model.'+m)
    for n, c in vars(mod).items():
        if inspect.isclass(c) and issubclass(c, enum.Enum) and c.__module__==mod.__name__ and "__cam_policy__" not in c.__dict__:
            und.append(f"{m}.{n}")
print("unmarked", len(und)); print(und)
# open enums: check *_native partner fields
from pydantic import BaseModel
import typing
miss=[]
for m in mods:
    mod = importlib.import_module('canonical_model.'+m)
    for n, c in vars(mod).items():
        if inspect.isclass(c) and issubclass(c, BaseModel) and c.__module__==mod.__name__:
            for f, fi in c.model_fields.items():
                ann=str(fi.annotation)
                for e in [x for x in typing.get_args(fi.annotation)] + [fi.annotation]:
                    if inspect.isclass(e) and issubclass(e, enum.Enum) and e.__dict__.get("__cam_policy__") and e.__dict__["__cam_policy__"].value=="open":
                        if f+"_native" not in c.model_fields: miss.append(f"{n}.{f}:{e.__name__}")
print("open enum fields lacking _native", len(miss)); print(miss[:40])

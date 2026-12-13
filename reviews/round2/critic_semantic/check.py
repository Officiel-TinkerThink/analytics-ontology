"""Load each CAM document, run the facade's own validation, then a deeper
walk the critic wrote (refs inside unnamed parts, alias checks, name clashes)."""
import sys, pathlib, collections
sys.path.insert(0, "/root/rounds/r2/canonical-model")
from pydantic import BaseModel
from canonical_model import load_document, Catalog, dump_document
from canonical_model.core import NamedElement, ModelElement, Ref
from canonical_model import semantic as S

def deep_refs(cat, node, scope="", out=None, where=""):
    out = [] if out is None else out
    if not isinstance(node, BaseModel):
        return out
    if isinstance(node, NamedElement):
        try:
            scope = cat.path_of(node)
        except LookupError:
            pass
    for fname, info in type(node).model_fields.items():
        val = getattr(node, fname)
        extra = info.json_schema_extra if isinstance(info.json_schema_extra, dict) else {}
        link = extra.get("x-link")
        items = val if isinstance(val, (tuple, list)) else (val,)
        for it in items:
            if link and isinstance(it, Ref):
                if link["target"] == "AggregateFunction" and it.ref in cat.aggregate_functions():
                    continue
                try:
                    cat.resolve(it, role=link["target"], scope=scope)
                except LookupError as e:
                    out.append((scope, f"{type(node).__name__}.{fname}", it.ref, str(e)))
            elif isinstance(it, tuple):
                for x in it:
                    if isinstance(x, Ref):
                        try: cat.resolve(x, scope=scope)
                        except LookupError as e: out.append((scope, f"{type(node).__name__}.{fname}", x.ref, str(e)))
            elif isinstance(it, BaseModel):
                deep_refs(cat, it, scope, out)
    return out

def alias_problems(doc):
    out = []
    def visit(node):
        if isinstance(node, S.DerivedMeasure):
            aliases = {i.alias for i in node.inputs}
            c = node.calculation
            for f in ("input", "numerator", "denominator", "base", "conversion"):
                a = getattr(c, f, None)
                if a is not None and a not in aliases:
                    out.append((node.name, f, a))
        if isinstance(node, BaseModel):
            for n in type(node).model_fields:
                v = getattr(node, n)
                for it in (v if isinstance(v, tuple) else (v,)):
                    visit(it)
    visit(doc)
    return out

def name_clashes(cat):
    seen = collections.Counter(e.path for e in cat._entries)
    return [p for p, n in seen.items() if n > 1]

if __name__ == "__main__":
    files = sys.argv[1:] or sorted(str(p) for p in pathlib.Path(__file__).parent.glob("*.cam.yaml"))
    for f in files:
        doc = load_document(pathlib.Path(f).read_text())
        cat = Catalog(doc)
        rt = load_document(dump_document(doc)) == doc
        print(f"== {pathlib.Path(f).name}: loads ok, dump/load equal={rt}")
        print("   facade dangling_refs:", cat.dangling_refs())
        d = deep_refs(cat, doc)
        print(f"   deep walk unresolved ({len(d)}):")
        for x in d: print("     ", x)
        print("   calc alias problems:", alias_problems(doc))
        print("   duplicate paths:", name_clashes(cat))

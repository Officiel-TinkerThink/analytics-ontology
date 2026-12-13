"""Ask the facade the questions an engine or agent would ask about the edge cases."""
import sys, pathlib
sys.path.insert(0, "/root/rounds/r2/canonical-model")
from pydantic import ValidationError
from canonical_model import load_document, Catalog
from canonical_model import semantic as S, core as C
from canonical_model.functions import BUILTIN_AGGREGATES as B

doc = load_document(pathlib.Path(__file__).with_name("edge.cam.yaml").read_text())
cat = Catalog(doc)
P = doc.projects[0]

def m(path): return cat.resolve(path, role="Measure")

print("1 additivity per measure (facade):")
for p in ["edge.orders.revenue_local", "edge.orders.revenue_usd", "edge.orders.buyers", "edge.orders.buyers_sketch",
          "edge.orders.avg_discount", "edge.balances.ending_balance", "edge.aov", "edge.net_revenue", "edge.orders.margin_pct_avg"]:
    info = cat.measure(p.rsplit(".", 1)[1])
    print(f"   {p:34s} {info.additivity:14s} unit={info.unit}")

print("2 MeasureInfo fields available to say WHICH dimension is non-additive:", [f for f in cat.measure('ending_balance').__dataclass_fields__])

print("3 fan-out: does the facade expose a join planner / fan-out check?",
      [n for n in dir(cat) if any(k in n for k in ("join", "path", "fan", "plan", "grain", "answer", "match"))])

print("4 NonAdditiveSpec on a non-time dimension (currency_code):")
try:
    S.NonAdditiveSpec(dimension=C.Ref(ref="edge.orders.currency_code"))
    print("   accepted by the class, but the link target is", S.NonAdditiveSpec.model_fields["dimension"].json_schema_extra)
except ValidationError as e:
    print("   rejected", e)

print("5 Duration in a custom grain (1 fiscal_year):")
try:
    C.Duration(quantity=1, unit="fiscal_year"); print("   accepted")
except ValidationError as e:
    print("   rejected:", e.errors()[0]["msg"][:80])

print("6 grain typo 'retail_wek' in a view filter caught?", "no" if cat.dangling_refs() == [] else cat.dangling_refs())

print("7 decomposition of AVG and STDDEV:", {k: [r.ref for r in B[k].decomposes_into] for k in ("avg", "stddev", "variance")})

print("8 approx_count_distinct linked to a mergeable sketch?", B["approx_count_distinct"].reaggregate_with, B["approx_count_distinct"].decomposes_into)

print("9 duplicate-insensitive flag on aggregates (min/max/count distinct survive fan-out)?",
      [f for f in B["min"].model_fields if "dup" in f or "idempot" in f])

print("10 SCD2 relationship: which key pair is the range key?")
r = next(x for x in P.relationships if x.name == "orders_customer_asof")
print("   match is per relationship:", r.match.value, "over", len(r.keys), "key pairs; KeyPair fields:", list(S.KeyPair.model_fields))

print("11 role-playing in the view: two members, same target, no path:")
v = P.views[0]
print("   ", [(e.alias, e.target.ref) for e in v.members if e.alias], "ExposedMember fields:", list(S.ExposedMember.model_fields))

print("12 many-to-many bridge: keys only describe one hop:", [ (k.from_key.target.ref, k.to_key.target.ref) for k in next(x for x in P.relationships if x.name=='accounts_customers').keys])

print("13 measure-as-dimension filter context field?", [f for f in S.Dimension.model_fields if "filter" in f or "context" in f])

# --- prototype pre-aggregation matcher, using only what the model holds
def can_answer(rollup, measure_path, dims, grain):
    meas = m(measure_path)
    stored = {x.ref for x in rollup.measures}
    rdims = {x.ref for x in rollup.dimensions}
    order = ["day", "week", "month", "quarter", "year"]
    coarser = order.index(grain) >= order.index(rollup.grain)
    if not set(dims) <= rdims or not coarser:
        return "no (dims or grain)"
    if isinstance(meas, S.DerivedMeasure):
        add = cat.additivity(meas).value
        return f"facade says {add}; inputs in rollup={all(i.measure.ref in stored or ('edge.orders.'+i.measure.ref.split('.')[-1]) in stored for i in meas.inputs)}"
    a = cat.additivity(meas).value
    if a == "additive":
        return "yes (re-aggregate with %s)" % B[meas.function.ref].reaggregate_with.ref
    exact = (grain == rollup.grain) and set(dims) == rdims
    return f"{a}: only exact grain -> {exact}"

print("14 pre-aggregation matching on daily_rollup (prototype planner over model facts):")
ru = next(x for x in P.pre_aggregations if x.name == "daily_rollup")
for meas, dims, g in [("edge.orders.revenue_usd", ["edge.orders.status"], "month"),
                      ("edge.orders.buyers", [], "month"),
                      ("edge.orders.buyers", ["edge.orders.status"], "day"),
                      ("edge.orders.avg_discount", [], "month"),
                      ("edge.orders.buyers_sketch", [], "month"),
                      ("edge.aov", [], "month")]:
    print(f"   {meas:28s} by {dims} @{g}: {can_answer(ru, meas, dims, g)}")
bal = next(x for x in P.pre_aggregations if x.name == "balance_rollup")
print("   ending_balance @month from balance_rollup:", can_answer(bal, "edge.balances.ending_balance", [], "month"),
      "| rollup holds the 'within' entity account?", "edge.balances.account" in {d.ref for d in bal.dimensions})

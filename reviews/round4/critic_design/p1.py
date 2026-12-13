import sys; sys.path.insert(0, "/root/rounds/r4/canonical-model")
import canonical_model.types as T, canonical_model.core as C
print(T.TIME_GRAINS)
print(sorted(set(T.TIME_GRAINS)-{u.value for u in C.TimeUnit}))
from canonical_model.semantic import CustomGrain, Calendar
from canonical_model.core import GrainDuration, Grain
print(GrainDuration.model_fields.keys(), Grain.model_fields.keys())
cg=CustomGrain(name='fiscal_quarter', base='week', interval=GrainDuration(quantity=13, grain='week'), origin='2024-02-05')
cal=Calendar(name='c', custom_grains=(cg,))
print("week->fiscal_quarter custom 13wk:", T.rolls_up_to('week','fiscal_quarter',cal), " month->fiscal_quarter:", T.rolls_up_to('month','fiscal_quarter',cal))
print("fiscal_quarter->year w/o fstart:", T.rolls_up_to('fiscal_quarter','year',cal))
print("day->fiscal_month:", T.rolls_up_to('month','fiscal_month'), T.rolls_up_to('fiscal_month','month'))
print("week->retail_month default cal:", T.rolls_up_to('week','retail_month'))
try: print(Grain(unit='fiscal_quarter'))
except Exception as e: print("Grain(unit=fiscal_quarter) rejected:", type(e).__name__)

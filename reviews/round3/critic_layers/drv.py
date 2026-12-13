import sys, yaml, pathlib
sys.path.insert(0,'/root/rounds/r3/canonical-model')
from canonical_model import Catalog, load_document
from canonical_model.engineering import derivation_covers
from canonical_model.core import TimeUnit
doc=load_document(pathlib.Path('/root/rounds/r3/canonical-model/examples/engineering.yaml').read_text())
a=[x for x in doc.data_projects[0].derived_artifacts if x.name=='rollup_sales_monthly'][0]
print(derivation_covers(a, measures=('distribution.order_lines.net_sales',), dimensions=('distribution.order_lines.product_key',), time_grain=TimeUnit.quarter))
flt={'kind':'comparison','op':'eq','left':{'kind':'column_ref','column':'region'},'right':{'kind':'literal','value':'EAST'}}
print('filter on non-kept dim:', derivation_covers(a, measures=('distribution.order_lines.net_sales',), time_grain=TimeUnit.month, filters=(flt,)))
print('week:', derivation_covers(a, measures=('distribution.order_lines.net_sales',), time_grain=TimeUnit.week))
print('no time grain asked (all time):', derivation_covers(a, measures=('distribution.order_lines.net_sales',)))
c=Catalog(doc)
import inspect
print([m for m in dir(c) if 'roll' in m or 'plan' in m or 'resolve' in m])

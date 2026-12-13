import sys; sys.path.insert(0, "/root/rounds/r4/critic_design")
from common import *
# Schema.layer disagrees with WarehouseLayer
d = load("engineering.yaml", [("          - name: staging\n            layer: staging", "          - name: staging\n            layer: mart")])
print([f for f in findings(d)])
c = Catalog(d)

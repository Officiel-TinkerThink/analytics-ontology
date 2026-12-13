import sys; sys.path.insert(0,'/root/rounds/r3/canonical-model')
from canonical_model.stewardship import *
from canonical_model.governance import stewardship_findings
import inspect
H={'actor_type':'human','principal':'x'}
A=Actor(**H)
def tryit(desc, f):
    try: r=f(); print('OK ',desc, getattr(r,'status',r) if not isinstance(r,list) else r)
    except Exception as e: print('ERR',desc, str(e).replace('\n',' ')[:180])
tryit('draft->certified', lambda: Lifecycle(status='draft').transition(LifecycleStatus.certified, at='2026-01-01T00:00:00Z', by=A))
tryit('in_review->certified via transition (no approval visible at Lifecycle level)', lambda: Lifecycle(status='in_review').transition(LifecycleStatus.certified, at='2026-01-01T00:00:00Z', by=A))
tryit('history inconsistent with status', lambda: Lifecycle(status='certified', history=[{'from_status':'draft','to_status':'in_review','at':'2026-01-01T00:00:00Z','by':H}]))
tryit('history illegal jump', lambda: Lifecycle(status='certified', history=[{'from_status':'draft','to_status':'certified','at':'2026-01-01T00:00:00Z','by':H}]))
print(inspect.signature(stewardship_findings))

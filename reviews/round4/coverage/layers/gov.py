import sys; sys.path.insert(0,'/root/rounds/r4/canonical-model')
from canonical_model.stewardship import *
from canonical_model.stewardship import LIFECYCLE_TRANSITIONS
import inspect
print({k.value if hasattr(k,'value') else k:[x.value for x in v] for k,v in LIFECYCLE_TRANSITIONS.items()})
print(inspect.signature(Lifecycle.transition))
L=Lifecycle(status='draft')
def tryit(desc, f):
    try: r=f(); print('OK ',desc, getattr(r,'status',r))
    except Exception as e: print('ERR',desc, str(e).replace('\n',' ')[:200])
tryit('draft->certified', lambda: L.transition('certified', at='2026-01-01T00:00:00Z', by={'actor_type':'human','principal':'alice'}))
tryit('draft->canonical', lambda: L.transition('canonical', at='2026-01-01T00:00:00Z', by={'actor_type':'human','principal':'alice'}))
tryit('construct certified w/o approval', lambda: Stewardship(owner='a', lifecycle={'status':'certified'}))
tryit('certified, ai_drafted, no approval', lambda: Stewardship(owner='a', lifecycle={'status':'certified'}, authorship={'definition_origin':'ai_drafted'}))
tryit('certified, ai_drafted, approval by ai agent', lambda: Stewardship(owner='a', lifecycle={'status':'certified'}, authorship={'definition_origin':'ai_drafted','approvals':[{'by':{'actor_type':'ai_agent','principal':'bot'},'at':'2026-01-01T00:00:00Z','decision':'approved'}]}))
tryit('certified, approval by human who drafted it (self-approval)', lambda: Stewardship(owner='a', lifecycle={'status':'certified'}, authorship={'definition_origin':'human','drafted_by':{'actor_type':'human','principal':'alice'},'approvals':[{'by':{'actor_type':'human','principal':'alice'},'at':'2026-01-01T00:00:00Z','decision':'approved'}]}))
tryit('certified, latest approval is rejected after approved', lambda: Stewardship(owner='a', lifecycle={'status':'certified'}, authorship={'approvals':[{'by':{'actor_type':'human','principal':'bob'},'at':'2026-01-01T00:00:00Z','decision':'approved'},{'by':{'actor_type':'human','principal':'carol'},'at':'2026-02-01T00:00:00Z','decision':'rejected'}]}))
tryit('certified with no owner', lambda: Stewardship(lifecycle={'status':'certified'}, authorship={'approvals':[{'by':{'actor_type':'human','principal':'bob'},'at':'2026-01-01T00:00:00Z','decision':'approved'}]}))
tryit('deprecated without replacement', lambda: Lifecycle(status='deprecated'))
tryit('retired -> certified', lambda: Lifecycle(status='retired').transition('certified', at='2026-01-01T00:00:00Z', by={'actor_type':'human','principal':'x'}))
tryit('history inconsistent with status', lambda: Lifecycle(status='certified', history=[{'from_status':'draft','to_status':'in_review','at':'2026-01-01T00:00:00Z','by':'x'}]))
tryit('review_every overdue', lambda: Lifecycle(status='certified', review_every={'quantity':90,'unit':'day'}, last_reviewed_on='2020-01-01'))

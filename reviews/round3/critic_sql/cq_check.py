import sys, json, re
sys.path.insert(0, "/root/rounds/r3/canonical-model")
from canonical_model import analysis as A, sql as S
from canonical_model.parse_sql import parse_detailed
from run_corpus import hf

import pytest
import ai.kbrank as mod

CASES = [
    ("kbr_hybrid_rank", (1,)),
    ("kbr_effective_filter", (1,)),
    ("kbr_synonym_highlight", (1,)),
    ("kbr_doc_aggregate", (1,)),
    ("kbr_alias_dict", (1,)),
    ("kbr_score_explain", (1,)),
    ("load_kbrank", (1,)),
    ("build_kbrank", (1,)),
    ("render_kbrank", (1,)),
    ("validate_kbrank", (1,)),
    ("metrics_kbrank", (1,)),
    ("audit_kbrank", (1,)),
    ("fallback_kbrank", (1,)),
    ("determinism_kbrank", (1,)),
    ("replay_kbrank", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None

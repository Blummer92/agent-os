#!/usr/bin/env python3
"""Produce deterministic output/exception oracles from an isolated CKR source tree."""
from __future__ import annotations
import argparse
import json

def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
        return {"ok":True}
    except Exception as e:
        return {"exception":type(e).__name__, "message":str(e)}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--case",choices=("validators","serializers","packet"),required=True)
    case=parser.parse_args().case
    if case=="validators":
        from agent_memory_context_manager.lesson_enrichment import _text, _refs
        class Subclass(str): pass
        vals=[("",),(" ",),("ok",),("x"*512,),("x"*513,),("x"*1024,),("x"*1025,),
              ("\x01",),(Subclass("ok"),),(100,)]
        tuples=[(),("ok",),("x"*513,),("x"*1024,),("x"*1025,),
                ("x",)*20,("x",)*21,(Subclass("ok"),),(100,)]
        result={"text":[outcome(_text,x[0],"field") for x in vals],
                "refs":[outcome(_refs,x,"refs") for x in tuples]}
    elif case=="serializers":
        from agent_memory_context_manager.lesson_preflight import LessonPreflightResult, LessonRetrievalStatus
        from agent_memory_context_manager.decision_preflight import DecisionPreflightResult, DecisionRetrievalStatus
        from agent_memory_context_manager.coding_knowledge_selection import RetrievalEscalation
        lesson=LessonPreflightResult(
            lesson_retrieval_status=LessonRetrievalStatus.NOT_NEEDED,
            candidate_count=3, selected_count=0, selected_lesson_ids=(),
            selection_reason_codes=("not-needed",), canonical_github_refs=("github:a",),
            knowledge_refs=("lesson:b",), stale_or_conflicting_count=1,
            retrieval_escalation=RetrievalEscalation.NONE, source_authority="advisory-only",
            handoff_projection={"known_facts":["one"],"prior_decisions":[]},
            rejected_candidate_provenance=({"id":"foo","reason":"bar"},),
            retrieval_diagnostics={"internal_only":7},
        )
        decision=DecisionPreflightResult(
            decision_retrieval_status=DecisionRetrievalStatus.NOT_NEEDED,
            candidate_count=2, selected_count=0, selected_decision_ids=(),
            selection_reason_codes=("not-needed",), canonical_github_refs=("github:c",),
            knowledge_refs=(), superseded_or_stale_count=1,
            retrieval_escalation=RetrievalEscalation.NONE, verification_required=True,
            source_authority="secondary-index", handoff_projection={"stop_conditions":["hold"]},
        )
        result={"lesson":lesson.to_dict(),"decision":decision.to_dict()}
        assert "selection" not in result["lesson"]
        assert "retrieval_diagnostics" not in result["lesson"]
        assert "selection" not in result["decision"]
    else:
        from agent_memory_context_manager.packet_validation import validate_handoff_packet
        result={"empty":validate_handoff_packet({}),
                "only_compute":validate_handoff_packet({"compute_limits":{}}),
                "malformed":validate_handoff_packet({"branch":" ","pr_number":True,"compute_limits":{
                    "max_files_to_inspect":False,"targeted_tests_only":"no","no_full_scheduler_suite":None}})}
    print(json.dumps(result,sort_keys=True,separators=(",",":"),ensure_ascii=True))
if __name__=="__main__":
    main()

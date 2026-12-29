import math
import sqlite3
import statistics
import sys
import time
import tracemalloc
from dataclasses import replace
from agent_memory_context_manager import lesson_fts5_shadow as f
from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest, KnowledgeCurrentness
from agent_memory_context_manager.lesson_activation_bridge import _bound_relevant_lessons_with_order
from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence, consume_lesson_preflight

def now(): return time.perf_counter_ns()/1e6
def summary(values):
    return [round(statistics.median(values),3),round(sorted(values)[math.ceil(.95*len(values))-1],3)]
def request():
    return CodingKnowledgeRequest(task_reference="Synthetic replay benchmark",
          ecosystem_hints=("python",), capability_keywords=("failure-avoidance", "duplicate validator"),
          specialized_knowledge_required=True)
def catalog(n):
    item=LessonRecordEvidence(lesson_id="LL-1",title="Avoid duplicate validator",
       source_revision="2026-12-12T00:00:00Z", ecosystem="python",capability_kind="failure-avoidance",
       status="New",surface_before_work=True,currentness=KnowledgeCurrentness.CURRENT,
       what_to_do_next_time="Review controlled evidence",guardrail="Do not bypass policy",
       canonical_github_refs=("https://github.com/Blummer92/agent-os/issues/4319",), evidence_refs=())
    return tuple(replace(item,lesson_id=f"LL-{i}",title=(item.title if i%11==0 else f"Quality example {i}")) for i in range(1,n+1))
def baseline(req,rows):
    bounded, order = _bound_relevant_lessons_with_order(req,rows)
    return consume_lesson_preflight(req,bounded,_ranked_order=order)
def main():
    print(sys.version.split()[0], sqlite3.sqlite_version)
    real = sqlite3.connect
    req=request()
    for n in (100,500,3200):
        rows=catalog(n); sql={}
        class Timed(sqlite3.Connection):
            def execute(self, query, parameters=()):
                phase = "index" if query.startswith("CREATE") else "populate" if query.startswith("INSERT") else "lookup"
                t=now(); result=super().execute(query,parameters)
                if phase=="lookup":
                    result=Lookup(result,t)
                else: sql[phase]=sql.get(phase,0)+now()-t
                return result
        class Lookup:
            def __init__(self,cursor,start): self.cursor,self.start=cursor,start
            def fetchall(self):
                res=self.cursor.fetchall(); sql["lookup"]=now()-self.start; return res
        def connect(name):
            start=now(); con=real(name,factory=Timed); sql["connect"]=now()-start; return con
        series={k:[] for k in ("connect","index","populate","lookup","query","baseline","shadow")}
        f.sqlite3.connect=connect
        try:
            for _ in range(15):
                sql.clear()
                t=now(); f._query(req); series["query"].append(now()-t)
                t=now(); baseline(req,rows); series["baseline"].append(now()-t)
                t=now(); result=f.compare_fts5_shadow(req,rows,snapshot_complete=True)
                series["shadow"].append(now()-t)
                assert result.state=="scored"
                for key,v in sql.items(): series[key].append(v)
        finally:
            f.sqlite3.connect=real
        peaks={}
        for key,run in {"baseline":lambda:baseline(req,rows),"shadow":lambda:f.compare_fts5_shadow(req,rows,snapshot_complete=True)}.items():
            tracemalloc.start(); run(); _,peak=tracemalloc.get_traced_memory(); tracemalloc.stop()
            peaks[key]=round(peak/1024)
        print(n,{k:summary(v) for k,v in series.items()}, "Python heap KiB",peaks)
if __name__ == "__main__": main()

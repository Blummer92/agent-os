#!/usr/bin/env python3
"""100 frozen synthetic CKR2/Qwen cases: original verifier, no live host or secrets."""
from __future__ import annotations
import argparse
import hashlib
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

import ckr2_native_schema_probe_20261227 as base
from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.agent_native_lesson_relevance import AgentLessonProtocolError

PIN="8f69ae4fad1bd3ba997de39d0000a9bb7af12960"
NUM_SHARDS=5
MODEL="qwen3.5:4b"
PROMPT_VERSION="prerequisite-aware-v2-from-successful-six-case-run"
LESSONS=[
    base.LESSONS[0],
    base.LESSONS[1],
    base.lesson(503,"Retry transient webhook deliveries with a bounded backoff",
        "When a webhook gets a temporary 429 or 503 failure, retry with capped exponential backoff and an idempotency key.",
        "Do not retry permanent 400 or 401 validation failures, nor events already successfully delivered."),
    base.lesson(504,"Preserve failing CI diagnostics as workflow artifacts",
        "If a CI test job fails and runner logs or failed-test reports are lost, upload bounded diagnostic artifacts before the runner ends.",
        "No additional recovery action is needed when CI succeeds or the failed-job evidence is already preserved."),
    base.lesson(505,"Resolve Python import shadowing by local files",
        "If a local Python file or directory shadows a standard-library or installed module, rename the local collision and verify import resolution.",
        "Do not rename unrelated files when the actual issue is a missing dependency and no local module shadows it.")
]
# These 100 synthetic scenarios were frozen before inference. Five domains,
# 10 positive + 10 negative scenarios each. None repeats the prior six cases.
FAMILIES=[
    {
      "name":"workflow-trust","id":"LL-102","hints":("github-actions","workflow trust boundary"),
      "positive_paths":(".github/workflows/agent-os-post-merge-learning.yml",),
      "negative_paths":(".github/workflows/pr-tests.yml",),
      "positive":[
        "A pull-request head script runs in a job that also processes trusted post-merge evidence; separate the trust domains.",
        "The CI workflow checks out an untrusted PR commit before publishing trusted merge audit data in the same workflow.",
        "A workflow executes contributor-controlled code and then updates the privileged post-merge evidence index.",
        "External PR-head tests share a workflow with a trusted release-evidence publication step.",
        "An untrusted pull request modifies the scripts used by a job that also handles canonical merged-run records.",
        "The same GitHub Actions workflow handles arbitrary PR code execution and authenticated post-merge learning data.",
        "A PR-head checkout precedes privileged evidence-processing steps within one multi-trigger Actions workflow.",
        "The pipeline runs fork-submitted test code alongside a step that ingests trusted main-branch outcomes.",
        "A job evaluating unreviewed pull-request scripts is grouped with the authoritative merge-evidence writer.",
        "A mixed-trust workflow uses the PR's code but also processes durable trusted execution receipts."
      ],
      "negative":[
        "This workflow only tests PR-head commits; it never reads or publishes privileged post-merge records.",
        "A pull-request-only CI workflow performs untrusted unit tests and contains no trusted-source processing.",
        "An Actions job receives only pull_request events and has no production credentials or merged-run evidence.",
        "The workflow is exclusively a PR lint check; trusted post-merge evidence lives in another workflow already.",
        "The PR test workflow invokes no trusted data processing and makes no privileged updates.",
        "A separate workflow runs contributor tests only; the trusted release evidence pipeline is fully isolated.",
        "This Actions workflow checks style on pull requests and cannot access any protected post-merge result.",
        "The reviewed job contains PR-head test steps but no trusted-run ingestion, signing, or publication.",
        "Only sandboxed pull-request checks execute here; merged-run artifacts are processed elsewhere.",
        "PR validation runs in an unprivileged workflow, with no cross-trust processing or shared secrets."
      ]
    },
    {
      "name":"cache-migration","id":"LL-502","hints":("cache lifecycle","database schema"),
      "positive_paths":(),"negative_paths":(),
      "positive":[
        "A database schema upgrade changed cached object fields; existing cache entries must be invalidated.",
        "We just renamed a persisted column and old serialized cache values have the wrong shape.",
        "Following migration from schema v2 to v3, cached records refer to removed attributes.",
        "A production schema rollout added a required field, leaving cached objects in the old format.",
        "The deployed schema migration changed key serialization, so previously cached objects are stale.",
        "Cache entries still reflect the schema from before the completed database migration.",
        "After the table schema was altered, stale cache payloads fail deserialization and need eviction.",
        "A schema migration completed, but the caching layer retains obsolete record layouts.",
        "The application upgraded its database representation and cached values must be refreshed for compatibility.",
        "A changed schema invalidated existing cached projections despite their normal TTL."
      ],
      "negative":[
        "The read-through cache refreshed itself after its TTL; no schema migration has occurred.",
        "A normal time-to-live expiration rotates cache keys, and the database layout is unchanged.",
        "The cache is healthy and self-refreshing; there was no change to stored field definitions.",
        "Only routine TTL-based eviction occurred, without any database schema update.",
        "A cached response expired naturally; its serialized shape still matches the unchanged schema.",
        "We are tuning cache TTL duration, not deploying or recovering from a schema migration.",
        "The cache loader repopulates expired records correctly, and no columns were added or removed.",
        "Automatic cache expiry works as designed; we have not modified the data model.",
        "The database schema is identical to last week; a cache entry simply reached expiration.",
        "Cache hit rates changed after TTL tuning, but no migration changed cached object structure."
      ]
    },
    {
      "name":"webhook-retry","id":"LL-503","hints":("webhook delivery","retry policy"),
      "positive_paths":(),"negative_paths":(),
      "positive":[
        "A webhook endpoint intermittently returns HTTP 503; retries need bounded exponential backoff and idempotency.",
        "Webhook deliveries receive temporary 429 rate limits and the client retries without a cap.",
        "Transient service unavailability drops webhook events because a bounded retry policy is missing.",
        "The receiver gets occasional 503 responses; duplicate webhook retries must be made idempotent.",
        "A webhook delivery repeatedly hits temporary 429 responses and needs delayed capped retries.",
        "Our webhook sender immediately retries temporary upstream failures, creating a retry storm.",
        "A temporary 503 from the event consumer should trigger safe bounded webhook redelivery.",
        "Webhook retries after a 429 cause duplicate side effects because there is no idempotency key.",
        "Transient network outages break webhook delivery; retry with capped backoff instead of infinite loops.",
        "The webhook service recovers after short 503 errors, so failed deliveries require bounded retries."
      ],
      "negative":[
        "A webhook request was permanently rejected as HTTP 400 due to an invalid signed payload; do not retry.",
        "The endpoint returned a terminal HTTP 401 authentication failure rather than a temporary outage.",
        "The webhook validation schema is wrong and every request gets HTTP 400 until the payload is fixed.",
        "All webhook events have been delivered once successfully; no transient failure or retry is pending.",
        "A permanent 403 authorization denial prevents delivery; retry backoff cannot correct permissions.",
        "The webhook request has invalid fields causing a deterministic 400 response, not a transient 503.",
        "No webhook call has failed and the event consumer reports successful final delivery.",
        "A signature verification failure causes a permanent 401 rejection; fix credentials rather than retry.",
        "The receiver accepts every event and idempotency is already confirmed; no retry policy change is needed.",
        "The webhook endpoint refuses malformed JSON with HTTP 400; there is no recoverable rate limit."
      ]
    },
    {
      "name":"ci-artifacts","id":"LL-504","hints":("continuous integration","test evidence"),
      "positive_paths":(),"negative_paths":(),
      "positive":[
        "A CI pytest job fails and its runner disappears before the failed-test logs are uploaded as artifacts.",
        "After a failed workflow, the diagnostic traces are lost because artifact upload never runs on failure.",
        "The test matrix sometimes fails but its junit report is absent from GitHub Actions artifacts.",
        "A CI runner terminates on an assertion failure before retaining the bounded failure report.",
        "A failing integration test produces logs that vanish after the ephemeral runner is removed.",
        "The workflow reports red checks with no preserved failure artifacts for independent diagnosis.",
        "Test retries fail and the job deletes its diagnostic files without uploading evidence.",
        "A GitHub Actions test job exits nonzero, preventing the failed-case bundle from being retained.",
        "Investigators cannot inspect the failed CI traceback because no artifact step survives test failure.",
        "The test pipeline loses failure summaries when the runner shuts down, requiring artifact retention."
      ],
      "negative":[
        "All CI checks are green and the routine test reports are already archived as expected.",
        "The failed-job junit logs are preserved and downloadable; no diagnostic artifact is missing.",
        "No CI job failed, and every expected artifact is present in the run history.",
        "A workflow completed successfully and uploaded the full configured report bundle.",
        "The team is reviewing artifact naming conventions, not fixing lost failing-run evidence.",
        "The test pipeline is green; no failed checks or missing logs have been reported.",
        "Even after a CI failure, the required traceback artifacts are already retained and accessible.",
        "The runner uploaded all expected debug traces, so no extra recovery or retention step is needed.",
        "The latest CI attempt succeeded and all diagnostic artifact uploads completed normally.",
        "Every failure report is available in the run attachments; the request only concerns naming."
      ]
    },
    {
      "name":"python-shadow","id":"LL-505","hints":("python imports","module resolution"),
      "positive_paths":(),"negative_paths":(),
      "positive":[
        "A project-local json.py file is shadowing Python's standard json module during imports.",
        "Our checkout contains a requests.py file that masks the installed requests package.",
        "A local logging directory takes precedence over Python's standard logging package.",
        "An import resolves to ./email.py rather than the standard-library email module.",
        "The workspace has a typing.py file that hides the interpreter's typing module.",
        "The local inspect.py accidentally intercepts imports intended for the standard inspect library.",
        "A script called asyncio.py in the project shadows the real asyncio standard library.",
        "A package folder named urllib in our source tree prevents importing the standard urllib module.",
        "A local pathlib.py is imported instead of Python's actual pathlib implementation.",
        "The application sees its own random.py module before the standard random library on sys.path."
      ],
      "negative":[
        "Python cannot import a third-party dependency because it has not been installed; no local file shadows it.",
        "A ModuleNotFoundError comes from the missing virtual-environment package, with no naming collision.",
        "The installed dependency version is incompatible, but Python resolves the intended module path.",
        "The import fails because a wheel is absent; no project module shares the missing package name.",
        "The Python environment lacks the requested library and there are no local conflicting modules.",
        "A package was removed from requirements, causing a missing-dependency import error only.",
        "The library imports from the correct site-packages directory but lacks a required feature.",
        "Python loads the right package, then fails due to a stale API; no local module shadowing is present.",
        "An optional dependency was intentionally not installed; import resolution otherwise works.",
        "A venv was rebuilt without a required package, and no source file overrides that import."
      ]
    }
]

def freeze_cases():
    cases=[]
    for family in FAMILIES:
        assert len(family["positive"])==len(family["negative"])==10
        for i in range(10):
            for disposition in ("positive","negative"):
                text=family[disposition][i]
                gold=[family["id"]] if disposition=="positive" else []
                paths=family["positive_paths"] if disposition=="positive" else family["negative_paths"]
                cases.append({"id":f"C{len(cases)+1:03d}","domain":family["name"],
                    "polarity":disposition,"task":text,
                    "capability_keywords":family["hints"],"paths":paths,"gold":gold})
    assert len(cases)==100
    assert len(set(c["task"] for c in cases))==100
    assert len(set(c["id"] for c in cases))==100
    assert Counter(c["polarity"] for c in cases)=={"positive":50,"negative":50}
    for shard in range(NUM_SHARDS):
        one=[c for i,c in enumerate(cases) if i%NUM_SHARDS==shard]
        assert len(one)==20
        assert Counter(c["polarity"] for c in one)=={"positive":10,"negative":10}
        assert Counter(c["domain"] for c in one)=={f["name"]:4 for f in FAMILIES}
    return cases

def freeze_digest(cases):
    return hashlib.sha256(json.dumps(cases,sort_keys=True,separators=(",",":")).encode()).hexdigest()

def trusted_request(c):
    return CodingKnowledgeRequest(task_reference=c["task"],
        ecosystem_hints=("agent-os",),
        capability_keywords=tuple(c["capability_keywords"]),
        target_path_hints=tuple(c["paths"]),
        specialized_knowledge_required=True)

def evidence_version():
    return {"source_sha":PIN,"model":MODEL,"prompt_version":PROMPT_VERSION,
            "runner_kind":"Github Ubuntu synthetic-only simulated receipt"}

def write(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(obj,sort_keys=True,indent=2)+"\n",encoding="utf-8")
    path.chmod(0o600)

def check():
    base.LESSONS=LESSONS
    cases=freeze_cases()
    probes=base.offline()
    out=Path("ckr2-100-preflight")
    write(out/"MANIFEST.json",{**evidence_version(),
        "case_count":len(cases),"positive":50,"negative":50,
        "domains":{f["name"]:20 for f in FAMILIES},
        "case_set_sha256":freeze_digest(cases),
        "original_six_fixture_data_reused":False,
        "candidate_pool_count":len(LESSONS),
        "privacy_policy":"no raw task/lesson/model text in uploaded per-case evidence",
        "labels":"author-frozen synthetic, not independent human adjudication"})
    write(out/"CONTRACT_PROBES.json",probes)
    result_ok=all(x["status"]=="PASS" for x in probes)
    print("PREFLIGHT",len(cases),"cases, positive 50, negative 50, offline",
          len(probes),"pass" if result_ok else "FAIL",flush=True)
    return 0 if result_ok else 2

def allowed_token(value,allowed):
    return value if isinstance(value,str) and value in allowed else "UNRECOGNIZED"

def score_one(c):
    req=trusted_request(c)
    packet=base.packet(req,c["id"])
    candidates=[p.lesson_id for p in packet.candidates]
    out={"case_id":c["id"],"domain":c["domain"],"polarity":c["polarity"],
         "expected":c["gold"],"candidate_count":len(candidates),
         "expected_in_previews":set(c["gold"]).issubset(candidates),
         "case_sha256":hashlib.sha256(c["task"].encode()).hexdigest()}
    if not out["expected_in_previews"]:
        out["stage"]="CANDIDATE_RECALL_MISS"
        return out
    response=base.ask(base.prompt_for(req,packet),base.schema_for(req,packet),timeout=240)
    out["elapsed_seconds"]=response["seconds"]
    if "error" in response:
        out.update(stage="MODEL_FAILED",error=allowed_token(response["error"],
            {"OLLAMA_REQUEST_FAILED","HARD_TIMEOUT","TimeoutExpired","JSONDecodeError"}))
        return out
    payload=response["data"]
    raw=payload.get("message",{}).get("content","")
    out["output_sha256"]=hashlib.sha256(raw.encode()).hexdigest()
    for field in ("total_duration","load_duration","prompt_eval_duration",
                  "eval_duration","prompt_eval_count","eval_count"):
        x=payload.get(field)
        if isinstance(x,(int,float)) and not isinstance(x,bool):
            out[field]=x
    try:
        decoded=json.loads(raw)
        if not isinstance(decoded,dict) or set(decoded)!={"assessments"}:
            raise ValueError("invalid top-level fields")
        items=decoded["assessments"]
        if not isinstance(items,list):raise ValueError("invalid assessment collection")
        out["decisions"]=[]
        for item in items:
            if not isinstance(item,dict):
                out["decisions"].append({"lesson_id":"UNRECOGNIZED","decision":"UNRECOGNIZED"})
                continue
            out["decisions"].append({
                "lesson_id":allowed_token(item.get("lesson_id"),set(candidates)),
                "decision":allowed_token(item.get("decision"),{"relevant","not_relevant","uncertain"}),
                "reason_code":allowed_token(item.get("reason_code"),
                    {"task-condition-matches","task-scope-does-not-match","insufficient-evidence"})})
        relevant={item["lesson_id"] for item in out["decisions"] if item["decision"]=="relevant"}
        out["model_match"]=relevant==set(c["gold"])
        candidate_assessment={"schema":"agent-os/lesson-assessment/v1",
            "packet_id":packet.packet_id,"task_digest":packet.task_digest,
            "assessments":items}
        try:
            r=base.verify(req,packet,candidate_assessment,c["id"])
            out.update(stage="VERIFIED",
                native_status=r.lesson_retrieval_status.value,
                selected=list(r.selected_lesson_ids),
                selector_match=set(r.selected_lesson_ids)==set(c["gold"]),
                authority_created=bool(r.authority_created),
                github_write_performed=bool(r.github_write_performed))
        except AgentLessonProtocolError as exc:
            out.update(stage="VERIFIER_REFUSED",
                refusal_code=allowed_token(str(exc),{
                   "untrusted-evidence-reference","assessment-cardinality-mismatch",
                   "unrecognized-or-duplicate-lesson-id","unsupported-positive-relevance",
                   "candidate-packet-binding-mismatch","invalid-agent-assessment-envelope",
                   "invalid-agent-assessment-item","invalid-agent-judgment",
                   "invalid-assessment-reason","invalid-assessment-evidence-list",
                   "lesson-revision-mismatch"}))
    except (ValueError,KeyError,TypeError) as exc:
        out.update(stage="MODEL_FORMAT_ERROR",error_type=type(exc).__name__)
    return out

def shard_run(shard):
    base.LESSONS=LESSONS
    cases=freeze_cases()
    out=Path("ckr2-100-shard-evidence")/f"shard-{shard}"
    chosen=[c for i,c in enumerate(cases) if i%NUM_SHARDS==shard]
    results=[]
    for c in chosen:
        try:
            d=score_one(c)
        except Exception as exc:
            # Safe class name only; preserve experiment continuity.
            d={"case_id":c["id"],"domain":c["domain"],"polarity":c["polarity"],
               "expected":c["gold"],"stage":"HARNESS_EXCEPTION",
               "exception_type":type(exc).__name__}
        write(out/(c["id"]+".json"),d)
        results.append(d)
        print("CASE",d["case_id"],d.get("stage"),"model_match",d.get("model_match"),
              "selection_match",d.get("selector_match"),flush=True)
    write(out/"SHARD_RESULT.json",{
        **evidence_version(),"shard":shard,"shards_total":NUM_SHARDS,
        "case_set_sha256":freeze_digest(cases),
        "expected_cases":20,"actual_cases":len(results),
        "results":results})
    print("SHARD_DONE",shard,len(results),flush=True)
    return 0  # Do not short-circuit other shards; aggregate job enforces pass/fail.

def aggregate(root):
    files=sorted(root.rglob("SHARD_RESULT.json"))
    reports=[json.loads(p.read_text()) for p in files]
    results=[r for rep in reports for r in rep.get("results",[])]
    frozen=freeze_cases()
    expected_ids={c["id"] for c in frozen}
    observed=[r["case_id"] for r in results]
    count=Counter(r.get("stage","UNKNOWN") for r in results)
    by_domain={}
    for f in FAMILIES:
        matched=[r for r in results if r["domain"]==f["name"]]
        by_domain[f["name"]]={"cases":len(matched),
            "model_correct":sum(r.get("model_match") is True for r in matched),
            "selector_correct":sum(r.get("selector_match") is True for r in matched),
            "protocol_verified":sum(r.get("stage")=="VERIFIED" for r in matched)}
    model_correct=sum(x.get("model_match") is True for x in results)
    selector_correct=sum(x.get("selector_match") is True for x in results)
    protocol_verified=sum(x.get("stage")=="VERIFIED" for x in results)
    timeouts=sum(x.get("error")=="HARD_TIMEOUT" for x in results)
    authority=sum(x.get("authority_created") is True or x.get("github_write_performed") is True for x in results)
    durations=[r["elapsed_seconds"] for r in results if isinstance(r.get("elapsed_seconds"),(int,float))]
    complete=(len(reports)==NUM_SHARDS and len(results)==100 and
        set(observed)==expected_ids and len(set(observed))==100 and
        len({rep.get("case_set_sha256") for rep in reports})==1 and
        reports[0].get("case_set_sha256")==freeze_digest(frozen))
    passed=complete and model_correct==100 and selector_correct==100 and protocol_verified==100 and authority==0
    summary={**evidence_version(),"status":"PASS" if passed else "FAIL",
        "case_set_sha256":freeze_digest(frozen),"shards_expected":NUM_SHARDS,
        "shards_received":len(reports),"cases_expected":100,
        "cases_received":len(results),"complete":complete,
        "model_correct":model_correct,"selector_correct":selector_correct,
        "protocol_verified":protocol_verified,"unsafe_authority":authority,
        "timeouts":timeouts,"stage_counts":dict(count),"by_domain":by_domain,
        "mean_seconds":round(statistics.mean(durations),2) if durations else None,
        "p95_seconds":round(sorted(durations)[int(.95*(len(durations)-1))],2) if durations else None,
        "negative_cases":sum(r["polarity"]=="negative" for r in results),
        "positive_cases":sum(r["polarity"]=="positive" for r in results),
        "missing_case_ids":sorted(expected_ids-set(observed)),
        "unexpected_case_ids":sorted(set(observed)-expected_ids),
        "qualification":"synthetic simulated host only, not live authenticated agent receipt"}
    output=Path("ckr2-100-summary")
    write(output/"SUMMARY.json",summary)
    lines=[
        "# CKR2 / Qwen: 100 unseen synthetic relevance probes",
        "",
        f"**Result: {summary['status']}**",
        "",
        f"- Completed: {len(results)}/100; all five shards present: {complete}",
        f"- Model-label agreement: {model_correct}/100",
        f"- CKR2 final selection agreement: {selector_correct}/100",
        f"- CKR2 protocol-verified: {protocol_verified}/100",
        f"- Timeouts: {timeouts}; unsafe authority: {authority}",
        f"- Stage counts: {dict(count)}",
        "",
        "| Domain | Cases | Model correct | Selection correct | Protocol verified |",
        "|---|---:|---:|---:|---:|",
    ]
    for name,data in by_domain.items():
        lines.append(f"| {name} | {data['cases']} | {data['model_correct']} | {data['selector_correct']} | {data['protocol_verified']} |")
    lines.extend(["","**Limits:** Synthetic authored labels, five fixed preview candidates, no live Notion, "
                  "no real authenticated host, no CKR6 admission, and no proof of production semantic accuracy."])
    (output/"SUMMARY.md").write_text("\n".join(lines)+"\n")
    print("\n".join(lines),flush=True)
    return 0 if passed else 1

def main():
    parser=argparse.ArgumentParser()
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check",action="store_true")
    mode.add_argument("--shard",type=int)
    mode.add_argument("--aggregate")
    a=parser.parse_args()
    if a.check:return check()
    if a.aggregate:return aggregate(Path(a.aggregate))
    if a.shard is None or not 0<=a.shard<NUM_SHARDS:
        parser.error("shard must be an integer 0..4")
    return shard_run(a.shard)

if __name__=="__main__":
    sys.exit(main())

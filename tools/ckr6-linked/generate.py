#!/usr/bin/env python3
"""Generate a code-linked LikeC4 model from real Python AST; never invent runtime edges."""
import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path("08_Tooling/agent-os-execution-service/src/agent_os_execution_service")
MODULES = (
 "ckr6_production/autonomous_service.py",
 "ckr6_production/autonomous_cli.py",
 "ckr6_production/ci_failure_source.py",
 "ckr6_production/debugging.py",
 "ckr6_production/host.py",
 "ckr6_production/factory.py",
 "ckr6_model_gateway/gateway.py",
 "ckr6_model_gateway/admission.py",
 "ckr6_scheduler_dispatch.py",
 "coding_worker_claude_scheduler_host.py",
 "coding_worker_claude_adapter.py",
 "ckr_guidance_delivery.py",
 "ckr6_production/github_transport.py",
 "ckr6_production/assignment_completion.py",
 "scheduler_coding_worker_adapter.py",
 "coding_worker_contract.py",
)
FOCUS = {"reconcile", "_reconcile_target", "_maybe_debug_failed_ci",
 "_latest_run", "bind_ci_debugging_callback", "_install_continuation",
 "_observe", "register", "read_verified_failed_attempt", "on_ci_run_completed",
 "_debug_failed_repair", "invocation_for_failure", "verify_debugging_failure",
 "invoke", "_admitted_composition", "_admitted_prompt", "_still_current",
 "resolve_guidance", "_guided_invoke", "run_verified_ci_repair_stage",
 "bind_ci_repair_runner", "_execute_bound_task", "guided_repair_launcher",
 "build_claude_coding_worker_invocation", "list_workflow_runs",
 "read_workflow_run", "list_run_jobs", "after_coding", "host", "start_task",
 "admit", "verify_launch_guidance", "_invoke_native"}
FIELDS = {"_on_verified_ci_failure", "_trusted_repair_runner", "_registered",
 "_completion", "_transport", "_sessions", "_dispatcher", "_guidance_read_rows",
 "ci_failure_source", "gateway", "read_verified_failed_attempt",
 "attempt_id", "head_sha", "pr_number", "run_id", "_scheduler_claim_ready"}
LOCALS = {"failure", "run", "head", "result", "guidance",
 "admission", "request", "outcome", "carriage", "proof"}
def ident(s):
 import re
 return "n_" + re.sub("[^a-zA-Z0-9_]", "_", s)
def safe(s):
 return str(s).replace("'", "’").replace("\\", "/").replace("\n", " ")[:150]
def url(sha, path, n):
 return "https://github.com/Blummer92/agent-os/blob/" + sha + "/" + path + "#L" + str(n)
def defs(tree):
 found={}
 def walk(node, prefix=""):
  for child in ast.iter_child_nodes(node):
   if isinstance(child,(ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
    name=prefix+child.name
    found[name]=child
    walk(child,name+".")
   else:walk(child,prefix)
 walk(tree)
 return found
def main():
 sha=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
 files={};chosen={};imports={}
 for rel in MODULES:
  path=str(ROOT/rel);mod=rel[:-3].replace("/",".")
  tree=ast.parse(Path(path).read_text(encoding="utf8"),filename=path)
  found=defs(tree);files[mod]=(rel,path,found)
  for name,node in found.items():
   if isinstance(node,ast.ClassDef) or (node.name in FOCUS and name.count(".") <= 1):
    chosen[(mod,name)]=node
  imported={}
  for imp in tree.body:
   if not isinstance(imp,ast.ImportFrom):continue
   prefix=mod.split(".")[:-1]
   if imp.level:prefix=prefix[:len(prefix)-imp.level+1]
   dest=".".join(prefix+([imp.module] if imp.module else [])) if imp.level else imp.module
   for alias in imp.names:imported[alias.asname or alias.name]=(dest,alias.name)
  imports[mod]=imported
 def fqn(mod,name):
  return "agentos."+ident(files[mod][0])+"."+".".join(ident(x) for x in name.split("."))
 symbols=[]; variables=[];edges=[];unresolved=[]
 for (mod,name),node in chosen.items():
  path=files[mod][1]
  kind="object" if isinstance(node,ast.ClassDef) else ("method" if "." in name else "function")
  symbols.append(dict(id=fqn(mod,name),name=name,kind=kind,path=path,line=node.lineno,url=url(sha,path,node.lineno)))
  if kind=="object":
   seen=set()
   for n in ast.walk(node):
    attr=n.attr if isinstance(n,ast.Attribute) and isinstance(n.value,ast.Name) and n.value.id=="self" else n.target.id if isinstance(n,ast.AnnAssign) and isinstance(n.target,ast.Name) else None
    if attr in FIELDS and attr not in seen:
     seen.add(attr);variables.append(dict(id=fqn(mod,name)+"."+ident("field_"+attr),name=attr,parent=fqn(mod,name),path=path,line=n.lineno,kind="field"))
   continue
  local=set()
  for n in ast.walk(node):
   if isinstance(n,(ast.Assign,ast.AnnAssign)):
    for t in n.targets if isinstance(n,ast.Assign) else [n.target]:
     if isinstance(t,ast.Name) and t.id in LOCALS and t.id not in local and len(local)<3:
      local.add(t.id);variables.append(dict(id=fqn(mod,name)+"."+ident("local_"+t.id),name=t.id,parent=fqn(mod,name),path=path,line=n.lineno,kind="local"))
   if not isinstance(n,ast.Call):continue
   target=None;expr=ast.unparse(n.func)
   if isinstance(n.func,ast.Attribute) and isinstance(n.func.value,ast.Name) and n.func.value.id=="self" and "." in name:
    target=(mod,name.rsplit(".",1)[0]+"."+n.func.attr)
   elif isinstance(n.func,ast.Name):
    target=(mod,n.func.id) if (mod,n.func.id) in chosen else imports[mod].get(n.func.id)
   if target in chosen:
    edges.append(dict(source=fqn(mod,name),target=fqn(*target),path=path,line=n.lineno,kind="AST call",expr=expr))
   elif isinstance(n.func,ast.Attribute) and expr.startswith(("self.","service.","runner.","trusted_host.","protected_claude_host.")):
    unresolved.append(dict(source=fqn(mod,name),expr=expr,path=path,line=n.lineno))
 for v in variables:
  if v["kind"]!="field":continue
  for (mod,name),node in chosen.items():
   if "." not in name or fqn(mod,name.rsplit(".",1)[0])!=v["parent"]:continue
   for n in ast.walk(node):
    if isinstance(n,ast.Attribute) and isinstance(n.value,ast.Name) and n.value.id=="self" and n.attr==v["name"]:
     write=isinstance(n.ctx,ast.Store)
     edges.append(dict(source=fqn(mod,name) if write else v["id"],target=v["id"] if write else fqn(mod,name),path=v["path"],line=n.lineno,kind="writes" if write else "reads",expr=n.attr))
 gaps=[]
 gateway=next(((m,n) for (m,q),n in chosen.items() if q=="ModelGateway.invoke"),None)
 if gateway:
  mod,node=gateway
  for n in ast.walk(node):
   if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=="_admitted_composition":
    if (mod,"ModelGateway._admitted_composition") not in chosen:
     gaps.append(dict(source=fqn(mod,"ModelGateway.invoke"),name="ModelGateway._admitted_composition",path=files[mod][1],line=n.lineno))
 def elem(code,kind,title,path,line,depth):
  p="  "*depth
  return [p+code+" = "+kind+" '"+safe(title)+"' {",p+"  link "+url(sha,path,line)+" 'Source line'",p+"  metadata {",p+"    source_line '"+str(line)+"'",p+"  }"]
 model=["// Generated from Python AST, not a runtime trace.","specification {",
 "  element system","  element module","  element object","  element method","  element function","  element variable","  element gap","}",
 "model {","  agentos = system 'CKR6 source-linked code' {"]
 for rel in MODULES:
  path=str(ROOT/rel)
  model+=elem(ident(rel),"module",rel,path,1,2)
  group=[s for s in symbols if s["path"]==path]
  for obj in sorted([s for s in group if "." not in s["name"]],key=lambda s:s["line"]):
   model+=elem(ident(obj["name"]),obj["kind"],obj["name"],path,obj["line"],3)
   for method in sorted([s for s in group if s["name"].startswith(obj["name"]+".") and s["name"].count(".")==1],key=lambda s:s["line"]):
    model+=elem(ident(method["name"].split(".")[-1]),"method",method["name"],path,method["line"],4)
    for v in [v for v in variables if v["parent"]==method["id"]]:
     model+=elem(ident("local_"+v["name"]),"variable",v["name"],path,v["line"],5);model.append("          }")
    model.append("        }")
   for v in [v for v in variables if v["parent"]==obj["id"]]:
    model+=elem(ident(("field_" if v["kind"]=="field" else "local_")+v["name"]),"variable",v["name"],path,v["line"],4);model.append("        }")
   model.append("      }")
  model.append("    }")
 model.append("    gaps = module 'Missing source targets' {")
 for i,g in enumerate(gaps):
  model+=elem("broken"+str(i),"gap",g["name"],g["path"],g["line"],3);model.append("      }")
 model+=["    }","  }"]
 seen=set()
 for e in edges:
  pair=e["source"],e["target"],e["kind"]
  if pair in seen or e["source"]==e["target"]:continue
  seen.add(pair)
  model+=["  "+e["source"]+" -> "+e["target"]+" '"+e["kind"]+"' {","    link "+url(sha,e["path"],e["line"])+" 'Callsite'","  }"]
 for i,g in enumerate(gaps):
  model+=["  "+g["source"]+" -> agentos.gaps.broken"+str(i)+" 'MISSING' {","    link "+url(sha,g["path"],g["line"])+" 'Broken callsite'","  }"]
 model+=["}","views {"]
 views={"modules":["agentos."+ident(f) for f in MODULES],
 "ci_wake":[s["id"] for s in symbols if s["name"].split(".")[-1] in {"reconcile","_maybe_debug_failed_ci","register","_observe","on_ci_run_completed"}],
 "lessons":[s["id"] for s in symbols if s["name"].split(".")[-1] in {"_debug_failed_repair","invoke","_admitted_prompt","resolve_guidance"}],
 "repair":[s["id"] for s in symbols if s["name"].split(".")[-1] in {"bind_ci_repair_runner","run_verified_ci_repair_stage","guided_repair_launcher"}],
 "polling":[s["id"] for s in symbols if s["name"].split(".")[-1] in {"_latest_run","list_workflow_runs","read_workflow_run","list_run_jobs"}],
 "variables":[v["id"] for v in variables[:40]],
 "gaps":["agentos.gaps"]+[g["source"] for g in gaps]}
 for name,nodes in views.items():
  model+=["  view "+name+" {","    title '"+name.replace("_"," ")+"'"]
  for id in dict.fromkeys(nodes):model.append("    include "+id)
  model.append("  }")
 model.append("}")
 output=Path("docs/ckr6-linked");output.mkdir(parents=True,exist_ok=True)
 (output/"model.c4").write_text("\n".join(model)+"\n")
 (output/"symbols.json").write_text(json.dumps(dict(sha=sha,symbols=symbols,variables=variables,edges=edges,unresolved=unresolved,gaps=gaps,warning="Static only: runtime not observed"),indent=2)+"\n")
 print(json.dumps(dict(symbols=len(symbols),variables=len(variables),edges=len(edges),unresolved=len(unresolved),gaps=gaps)))
if __name__=="__main__":main()

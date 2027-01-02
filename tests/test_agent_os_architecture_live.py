"""Read-only architecture export: positive and adversarial contract tests."""
from __future__ import annotations

import json
import re
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts import agent_os_architecture_live as arch


SOURCE = '''class TrustedCoderHost:
    def __init__(self, service):
        self.service = service
    def start_task(self, metadata, *, request_id):
        return observe_task_start(request_id)

def observe_task_start(request_id):
    return request_id
'''
YAML = '''name: CKR6
on:
  issue_comment:
    types: [created]
jobs:
  prewrite-admission:
    if: >-
      github.actor == 'Blummer92' &&
      vars.AGENT_OS_CKR6_PROTECTED_HOST_ENABLED == 'true'
    runs-on: ubuntu-latest
    steps:
      - run: python -m pkg.ckr6_alpha
  claim-bound-coding:
    needs: [prewrite-admission]
    if: needs.prewrite-admission.result == 'success'
    runs-on: self-hosted
    steps:
      - run: echo "blocked unless protected host exists"
'''


class ArchitectureTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = 'src/ckr6_alpha.py'
        (self.root / 'src').mkdir()
        (self.root / self.source).write_text(SOURCE, encoding='utf-8')
        (self.root / '.github/workflows').mkdir(parents=True)
        self.workflow = '.github/workflows/agent-os-ckr6.yml'
        (self.root / self.workflow).write_text(YAML, encoding='utf-8')
        subprocess.run(['git','init','-q',str(self.root)],check=True,stdout=subprocess.DEVNULL)
        subprocess.run(['git','-C',str(self.root),'config','user.email','test@example.com'],check=True)
        subprocess.run(['git','-C',str(self.root),'config','user.name','Unit Test'],check=True)
        subprocess.run(['git','-C',str(self.root),'add','.'],check=True)
        subprocess.run(['git','-C',str(self.root),'commit','-qm','fixture'],check=True)
        self.head=arch.git_head(self.root)
        self.nodes=[
            {'id':'pkg.ckr6_alpha','kind':'module','file':self.source,'line':None},
            {'id':'pkg.ckr6_alpha.TrustedCoderHost','kind':'class','file':self.source,'line':1},
            {'id':'pkg.ckr6_alpha.TrustedCoderHost.__init__','kind':'method','file':self.source,'line':2},
            {'id':'pkg.ckr6_alpha.TrustedCoderHost.start_task','kind':'method','file':self.source,'line':4},
            {'id':'pkg.ckr6_alpha.observe_task_start','kind':'function','file':self.source,'line':7},
            {'id':'pkg.ckr6_alpha.main','kind':'function','file':self.source,'line':7},
        ]
        self.edges=[{'from':'pkg.ckr6_alpha.TrustedCoderHost.start_task',
                     'to':'pkg.ckr6_alpha.observe_task_start','type':'uses'}]
        self.graph_path=self.root/'pyan.json'
        self.store()

    def store(self, **override):
        value={'head_sha':self.head,'status':'ok','nodes':self.nodes,'edges':self.edges,
               'nodes_truncated':False,'edges_truncated':False,
               'node_count':len(self.nodes),'edge_count':len(self.edges)}
        value.update(override)
        self.graph_path.write_text(json.dumps(value),encoding='utf-8')

    def build(self):
        return arch.build(self.root,self.graph_path,workflows=(self.workflow,),watch_runs=(49609853163,))

    def test_source_linked_symbols_methods_parameters_and_fields(self):
        model=self.build()
        rows={n['id']:n for n in model['nodes']}
        self.assertIn('pkg.ckr6_alpha.TrustedCoderHost.start_task::param::request_id',rows)
        self.assertIn('pkg.ckr6_alpha.TrustedCoderHost::field::service',rows)
        self.assertEqual(rows['pkg.ckr6_alpha.TrustedCoderHost.start_task']['url'],
                         f'https://github.com/Blummer92/agent-os/blob/{self.head}/{self.source}#L4')
        self.assertTrue(any(e['type']=='static-use' and e['evidence']=='pyan3-approximate'
                            for e in model['edges']))
        self.assertFalse(any(e.get('evidence')=='observed-runtime' for e in model['edges']))
        self.assertEqual(model['watch_run_ids'],[49609853163])

    def test_class_method_and_module_containment_uses_declared_symbols(self):
        model = self.build()
        pairs = {(edge["from"], edge["to"]): edge for edge in model["edges"]}
        module, klass = "pkg.ckr6_alpha", "pkg.ckr6_alpha.TrustedCoderHost"
        method = klass + ".start_task"
        self.assertEqual(pairs[(module, klass)]["type"], "declares-symbol")
        self.assertEqual(pairs[(klass, method)]["evidence"], "pyan3-declared-hierarchy")
        self.assertEqual(pairs[(klass, method)]["evidence_class"], arch.SOURCE_DEFINED)

    def test_generated_views_are_tagged_and_bounded(self):
        model = self.build()
        dsl = arch.generate_likec4(model)
        self.assertIn("    #source_defined", dsl)
        index = dsl.split("  view index {", 1)[1].split("  }", 1)[0]
        self.assertNotIn("include *", index)
        self.assertLessEqual(index.count("    include n_"), arch.MAX_VISIBLE_PER_VIEW)
        self.assertIn("autoLayout TopBottom", index)
        self.assertIn("(partial, see complete view)", index)
        elements = set(re.findall(r"^  (n_[0-9a-f]{16}) = ", dsl, re.M))
        complete = dsl.split("  view source_all {", 1)[1].split("  }", 1)[0]
        self.assertEqual(set(re.findall(r"include (n_[0-9a-f]{16})", complete)), elements)
        # A code label is shortened only in the view; the exact source
        # identifier remains linked and in the element's description.
        self.assertIn("Pinned source", dsl)

    def test_resume_boundary_edges_require_exact_declared_source(self):
        """Only pinned workflow/SSH/callback/stdout source can join the views."""
        ids = arch.RESUME_BOUNDARY_NODES
        nodes = {name: {"id": name, "file": "source.py", "label": name.rsplit(".", 1)[-1]}
                 for name in ids}
        t = ("08_Tooling/workflow-scheduler/src/workflow_scheduler/governance/"
             "governed_resume_codespaces.py")
        h = ("08_Tooling/agent-os-execution-service/src/agent_os_execution_service/"
             "governed_resume_entrypoint.py")
        c = ("08_Tooling/agent-os-execution-service/src/agent_os_execution_service/"
             "production_host_composition.py")
        cli = ("08_Tooling/workflow-scheduler/src/workflow_scheduler/governance/"
               "codespaces_first_route.py")
        source = {
            cli: '"resume": ("governed_resume_codespaces", "_execute_resume_cli"\n'
                 'getattr(target, handler)(args)\n',
            t: 'def _execute_resume_cli(args):\n'
               'run(["gh", "codespace", "ssh"])\n'
               '"python3 -m agent_os_execution_service.governed_resume_entrypoint "--handoff-id"\n'
               'payload = json.loads(completed.stdout)\n'
               'host = _verify_host_evidence(payload, handoff_id)\n',
            h: 'pilot_result = bindings.dispatch(pilot_input)\n'
               'print(run_governed_resume(argv, bindings=bindings))\n'
               '_pilot_evidence(result)\n_host_evidence(result)\n',
            c: 'def dispatch(pilot_input: object):\n'
               '    return run_single_issue_pilot(pilot_input)\n'
               'return GovernedResumeBindings(reconstruct, dispatch)\n',
        }
        edges = arch._declared_resume_boundaries(nodes, source.__getitem__)
        self.assertEqual({e["type"] for e in edges}, {
            "declares-fixed-cli-handler",
            "declares-ssh-module-entry",
            "declares-bound-dispatch-callback",
            "declares-ssh-stdout-evidence",
        })
        model = {"nodes": list(nodes.values()), "edges": edges}
        self.assertEqual(len(arch._governed_resume_path(model)), len(ids))

        # Fixed-table dynamic dispatch must have evidence at the caller.
        source[cli] = source[cli].replace("getattr(target, handler)(args)", "missing lookup")
        bad_edges = arch._declared_resume_boundaries(nodes, source.__getitem__)
        self.assertNotIn("declares-fixed-cli-handler", {e["type"] for e in bad_edges})
        self.assertEqual(arch._governed_resume_path({"nodes": list(nodes.values()),
                                                    "edges": bad_edges}), [])
        source[cli] = source[cli].replace("missing lookup", "getattr(target, handler)(args)")
        # A missing SSH invocation is NOT bridged by a cosmetic call arrow.
        source[t] = source[t].replace("python3 -m", "broken command")
        edges = arch._declared_resume_boundaries(nodes, source.__getitem__)
        self.assertNotIn("declares-ssh-module-entry", {e["type"] for e in edges})
        self.assertEqual(arch._governed_resume_path({"nodes": list(nodes.values()),
                                                    "edges": edges}), [])


    def test_codespaces_resume_zoom_reuses_source_edges_and_links(self):
        """Synthetic graph tests projection, not a claimed live execution."""
        model = self.build()
        directory = ("08_Tooling/workflow-scheduler/src/workflow_scheduler/"
                     "governance/governed_resume_codespaces.py")
        prefix = "workflow_scheduler.governance.governed_resume_codespaces."
        caller = prefix + "execute_governed_resume"
        callee = prefix + "_valid_ingress"
        def row(name, line):
            return {"id": prefix + name, "kind": "function",
                    "label": name, "file": directory, "line": line,
                    "url": arch.permalink(arch.REPO, model["head_sha"], directory, line)}
        model["nodes"].extend([row("execute_governed_resume", 164), row("_valid_ingress", 83)])
        source = arch.permalink(arch.REPO, model["head_sha"], directory, 168)
        model["edges"].append({
            "from": caller, "to": callee, "type": "static-use",
            "evidence": "pyan3-approximate", "evidence_class": arch.SOURCE_DEFINED,
            "url": source,
        })
        zoom = arch._resume_source_zoom(
            model, names=frozenset({"execute_governed_resume", "_valid_ingress"})
        )
        self.assertEqual({row["id"] for row in zoom}, {caller, callee})
        rendered = arch.generate_likec4(model)
        section = rendered.split("  view codespaces_resume_transport {", 1)[1].split("  }", 1)[0]
        first = "n_" + arch.sha256(caller.encode()).hexdigest()[:16]
        second = "n_" + arch.sha256(callee.encode()).hexdigest()[:16]
        self.assertIn(f"include {first}", section)
        self.assertIn(f"include {second}", section)
        self.assertIn(f"{first} -> {second}", rendered)
        self.assertIn(f'link {source} "Source evidence"', rendered)

    def test_codespaces_zoom_does_not_join_unrelated_source_components(self):
        model = self.build()
        root = ("08_Tooling/workflow-scheduler/src/workflow_scheduler/"
                "governance/governed_resume_codespaces.py")
        other = ("08_Tooling/workflow-scheduler/src/workflow_scheduler/"
                 "governance/codespaces_first_route.py")
        first = "workflow_scheduler.governance.governed_resume_codespaces.execute_governed_resume"
        second = "workflow_scheduler.governance.governed_resume_codespaces._valid_ingress"
        unrelated = "workflow_scheduler.governance.codespaces_first_route.resolve_ingress_route"
        for name, path in ((first, root), (second, root), (unrelated, other)):
            model["nodes"].append({
                "id": name, "kind": "function", "label": name.rsplit(".", 1)[-1],
                "file": path, "line": 10,
                "url": arch.permalink(arch.REPO, model["head_sha"], path, 10),
            })
        model["edges"].append({
            "from": first, "to": second, "type": "static-use",
            "evidence": "pyan3-approximate", "evidence_class": arch.SOURCE_DEFINED,
            "url": arch.permalink(arch.REPO, model["head_sha"], root, 20),
        })
        zoom = arch._resume_source_zoom(
            model, names=frozenset({
                "execute_governed_resume", "_valid_ingress", "resolve_ingress_route",
            }))
        self.assertEqual({n["id"] for n in zoom}, {first, second})
        self.assertNotIn(unrelated, {n["id"] for n in zoom})

    def test_codespaces_zoom_does_not_invent_missing_edges(self):
        model = self.build()
        path = ("08_Tooling/workflow-scheduler/src/workflow_scheduler/"
                "governance/governed_resume_codespaces.py")
        name = "workflow_scheduler.governance.governed_resume_codespaces.execute_governed_resume"
        model["nodes"].append({
            "id": name, "kind": "function", "label": "execute_governed_resume",
            "file": path, "line": 164,
            "url": arch.permalink(arch.REPO, model["head_sha"], path, 164),
        })
        rendered = arch.generate_likec4(model)
        key = "n_" + arch.sha256(name.encode()).hexdigest()[:16]
        self.assertIn(f"include {key}", rendered)
        self.assertNotIn(f"  {key} ->", rendered)
        self.assertNotIn(f"-> {key} ", rendered)

    def test_bounded_view_keeps_a_neighbour_for_each_connected_node(self):
        ranked=[{'id':name} for name in ('gateway','host','lonely','a','b','factory')]
        edges=[{'from':'factory','to':'gateway'},{'from':'factory','to':'host'},{'from':'a','to':'missing'}]
        def names(limit):
            return [n['id'] for n in arch._connected_selection(ranked,edges,limit)]
        self.assertEqual(names(4),['gateway','host','lonely','factory'])
        self.assertEqual(names(1),['lonely'])
        self.assertEqual(names(9),[n['id'] for n in ranked])

    def test_index_view_excludes_drill_down_copies(self):
        dsl = arch.generate_likec4(self.build())
        index = dsl.split('  view index {', 1)[1].split('  }', 1)[0]
        complete = dsl.split('  view source_all {', 1)[1].split('  }', 1)[0]
        copies = [line.split()[0] for line in dsl.splitlines()
                  if line.startswith('  unref_')]
        self.assertTrue(copies)
        self.assertNotIn('include *', index)
        for name in copies:
            self.assertNotIn(f'include {name}', index)
            self.assertNotIn(f'include {name}', complete)

    def test_callers_outside_the_focused_projection_are_recorded(self):
        value=json.loads(self.graph_path.read_text(encoding='utf-8'))
        model=self.build()
        self.assertEqual(model['referenced_outside_scope'],
                         sorted({e['to'] for e in value['edges'] if e['to'] in {n['id'] for n in model['nodes']}
                                 and e['from'] not in {n['id'] for n in model['nodes']}}))

    def test_real_workflow_declares_needs_guard_and_entrypoint(self):
        model=self.build()
        nodes={n['id']:n for n in model['nodes']}
        self.assertIn('variable::vars.AGENT_OS_CKR6_PROTECTED_HOST_ENABLED',nodes)
        jid=f'job::{self.workflow}::prewrite-admission'
        self.assertIn('vars.AGENT_OS_CKR6_PROTECTED_HOST_ENABLED',nodes[jid]['guard_expression'])
        self.assertTrue(any(e['type']=='declares-entrypoint' and e['from']==jid
                            and e['to']=='pkg.ckr6_alpha.main' for e in model['edges']))
        self.assertTrue(any(e['type']=='needs' and e['to']==f'job::{self.workflow}::claim-bound-coding'
                            for e in model['edges']))

    def test_static_model_and_html_output_are_json_backed(self):
        model=self.build()
        arch.write(model,self.root/'out')
        rendered=(self.root/'out/index.html').read_text(encoding='utf-8')
        dsl=(self.root/'out/architecture.c4').read_text(encoding='utf-8')
        self.assertIn(self.head,rendered)
        self.assertIn('Pinned source',dsl)
        self.assertIn('views {',dsl)
        self.assertIn('static-use',dsl)
        self.assertIn('https://api.github.com/repos/',rendered)
        self.assertIn('source-defined',rendered)

    def test_rejects_stale_or_truncated_evidence(self):
        for override in ({'head_sha':'0'*40},{'nodes_truncated':True},{'status':'scanner-error'},
                         {'edge_count':1_000}):
            with self.subTest(override=override):
                self.store(**override)
                with self.assertRaises(ValueError): self.build()
        self.store()

    def test_rejects_path_escape_and_duplicate_identity(self):
        self.nodes[0]['file']='../private/key.py'
        self.store()
        with self.assertRaises(ValueError): self.build()
        self.nodes[0]['file']=self.source
        self.nodes.append(dict(self.nodes[0]))
        self.store()
        with self.assertRaises(ValueError): self.build()

    def test_dirty_checkout_has_no_effect_on_immutable_links(self):
        model=self.build()
        (self.root/self.source).write_text('raise Exception("dirty")\n')
        again=self.build()
        self.assertEqual(model['nodes'],again['nodes'])
        self.assertEqual(model['edges'],again['edges'])

    def test_no_untrusted_markup_in_generated_html(self):
        model=self.build()
        model['nodes'][0]['label']='</script><img src=x onerror=alert(1)>'
        arch.write(model,self.root/'out')
        rendered=(self.root/'out/index.html').read_text(encoding='utf-8')
        self.assertNotIn('</script><img',rendered)
        self.assertIn('\\u003c/script\\u003e',rendered)

    def test_invalid_repository_or_watch_run_refuses(self):
        with self.assertRaises(ValueError):
            arch.build(self.root,self.graph_path,repo='evil.example.com/repo',workflows=(self.workflow,))
        with self.assertRaises(ValueError):
            arch.build(self.root,self.graph_path,workflows=(self.workflow,),watch_runs=(-1,))


if __name__=='__main__':
    unittest.main()
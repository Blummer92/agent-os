"""Project source-linked CKR6 review artifacts from the canonical graph."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
from xml.etree import ElementTree as ET


VIEWS = (
    ("Prewrite and trusted host", ("ckr6-admission",)),
    ("Scheduler claim and recovery", ("scheduler-internals", "issue-to-coding-task")),
    ("Gateway and guidance", ("ckr6-lesson-retrieval-and-delivery",)),
    ("Results and governance", ("ci-to-pr-update", "lesson-publishing")),
)
MAX_VIEW_SYMBOLS = 32
ADMISSION_SYMBOLS = (
    "agent_os_execution_service.ckr6_production.autonomous_producer.produce_direct_head",
    "agent_os_execution_service.ckr6_github_bridge.execute_envelope",
    "agent_os_execution_service.issue_start_lesson_preflight.activate_issue_start_lesson_preflight",
    "agent_memory_context_manager.lesson_retrieval_orchestrator.orchestrate_lesson_retrieval",
    "agent_memory_context_manager.coding_knowledge_selection._evaluate_applicability_with_signals",
    "agent_memory_context_manager.coding_knowledge_selection._approved_criterion_evidence",
)


def read(path):
    return json.loads(path.read_text())


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def use_key(edge):
    return edge["from"], edge["to"], edge["type"]


def draw_views(graph, linked, output):
    nodes = {node["id"]: node for node in graph["nodes"]}
    edges = {use_key(edge): edge for edge in graph["edges"]}
    document = ET.Element("mxfile", host="app.diagrams.net", agent="Agent OS linked architecture")
    sources = []
    unknown = []
    for number, (label, names) in enumerate(VIEWS, 1):
        all_ids = dict.fromkeys(ADMISSION_SYMBOLS if number == 1 else ())
        relationship_ids = set()
        for name in names:
            path = read(linked / "query" / "paths" / f"{name}.json")
            for method in path.get("methods", ()):
                for symbol, node in nodes.items():
                    if node.get("file") == method["file"] and symbol.endswith("." + method["symbol"]):
                        all_ids.setdefault(symbol, None)
            for stage in path.get("stages", ()):
                for symbol in stage["symbols"]:
                    all_ids.setdefault(symbol["id"], None)
            for hop in path.get("hops", ()):
                if hop["status"] != "source-path-found":
                    unknown.append({"path": name, "from": hop["from_stage"], "to": hop["to_stage"],
                                    "status": hop["status"]})
                for rel in hop["relationships"]:
                    key = (rel["source"], rel["target"], rel["type"])
                    if key in edges:
                        relationship_ids.add(key)
        # Keep named stages visible, then admit intermediary nodes from evidenced paths.
        ordered = [symbol for symbol in all_ids if symbol in nodes]
        for left, right, _ in sorted(relationship_ids):
            for symbol in (left, right):
                if symbol not in all_ids and symbol not in ordered:
                    ordered.append(symbol)
        shown = ordered[:MAX_VIEW_SYMBOLS]
        shown_set = set(shown)
        diagram = ET.SubElement(document, "diagram", id=f"view-{number}", name=label)
        model = ET.SubElement(diagram, "mxGraphModel", grid="1", gridSize="10", guides="1",
                              tooltips="1", connect="1", arrows="1", page="1",
                              pageScale="1", pageWidth="1400", pageHeight="1250")
        root = ET.SubElement(model, "root")
        ET.SubElement(root, "mxCell", id="0")
        ET.SubElement(root, "mxCell", id="1", parent="0")
        info = ET.SubElement(root, "mxCell", id="header", vertex="1", parent="1",
                             value=f"{label}\n{graph['head_sha']}\n{len(shown)} of {len(ordered)} path symbols. "
                                   "Amber: workflow declaration. Blue: static source evidence. "
                                   "Unresolved hops are listed separately.")
        ET.SubElement(info, "mxGeometry", x="28", y="14", width="1240", height="70", **{"as": "geometry"})
        ids = {}
        for index, symbol in enumerate(shown):
            node = nodes[symbol]
            nid = f"node-{index}"
            ids[symbol] = nid
            workflow = node["kind"] in {"job", "workflow", "workflow-trigger"}
            obj = ET.SubElement(root, "object", id=nid, label=node["label"], link=node["url"], tooltip=symbol)
            cell = ET.SubElement(obj, "mxCell", parent="1", vertex="1",
                                 style="rounded=1;whiteSpace=wrap;html=0;fillColor="
                                       + ("#fff2cc;strokeColor=#d6b656;" if workflow else "#dae8fc;strokeColor=#6c8ebf;"))
            ET.SubElement(cell, "mxGeometry", x=str(28 + index % 4 * 315), y=str(105 + index // 4 * 105),
                          width="265", height="62", **{"as": "geometry"})
            sources.append({"view": label, "kind": node["kind"], "source": symbol, "target": "",
                            "evidence": node["evidence"], "url": node["url"]})
        view_edges = [edge for key, edge in sorted(edges.items())
                      if key[0] in shown_set and key[1] in shown_set]
        for index, edge in enumerate(view_edges):
            workflow = edge.get("evidence", "").startswith("workflow-")
            cell = ET.SubElement(root, "mxCell", id=f"edge-{index}", parent="1", edge="1",
                                 source=ids[edge["from"]], target=ids[edge["to"]], value=edge["type"],
                                 style="edgeStyle=orthogonalEdgeStyle;endArrow=block;html=0;strokeColor="
                                       + ("#ba7b0c;dashed=1;" if workflow else "#5478af;"))
            ET.SubElement(cell, "mxGeometry", relative="1", **{"as": "geometry"})
            sources.append({"view": label, "kind": edge["type"], "source": edge["from"],
                            "target": edge["to"], "evidence": edge["evidence"], "url": edge.get("url", "")})
    ET.indent(document)
    ET.ElementTree(document).write(output / "CKR6_Current_Investigation.drawio", encoding="utf-8", xml_declaration=True)
    write_csv(output / "SOURCE_LINKS.csv", ["view", "kind", "source", "target", "evidence", "url"], sources)
    write_csv(output / "UNKNOWN_HOPS.csv", ["path", "from", "to", "status"], unknown)
    return len(sources), len(unknown)


def reconcile(graph, old_csv, reviews, checkout, output):
    nodes = {node["id"]: node for node in graph["nodes"]}
    static_inbound = Counter(e["to"] for e in graph["edges"] if e["type"] in {"static-use", "declares-entrypoint"})
    defined = f"https://github.com/Blummer92/agent-os/blob/{graph['head_sha']}"
    rows = []
    with old_csv.open(newline="", encoding="utf-8") as old:
        for record in csv.DictReader(old):
            symbol = record["symbol"]
            node = nodes.get(symbol)
            review = reviews.get(symbol)
            code_url = ""
            count = static_inbound[symbol]
            if review and node:
                path, needle = review["file"], review["needle"]
                content = (checkout / path).read_text().splitlines()
                line = next(i for i, text in enumerate(content, 1) if needle in text)
                code_url = f"{defined}/{path}#L{line}"
                disposition = "A" if count else "B"
                note = review["note"]
            elif node:
                disposition = "F"
                note = ("Static inbound connection present; execution and ownership were not independently checked."
                        if count else "No inbound static call; external and dynamic consumers were not exhausted.")
            else:
                disposition = "F"
                note = "Current linked graph did not project this ID. Check definition or scanner scope before deletion."
            rows.append({"symbol": symbol, "historical_definition": record["source_url"],
                         "current_definition": node["url"] if node else "",
                         "inbound_static_or_declared": count, "disposition": disposition,
                         "reviewed_caller": code_url, "finding": note})
    write_csv(output / "DISCONNECTED_RECONCILIATION.csv", list(rows[0]), rows)
    return {"rows": len(rows), "dispositions": dict(Counter(r["disposition"] for r in rows)),
            "still_projected": sum(bool(r["current_definition"]) for r in rows),
            "current_static_or_declared_inbound": sum(r["inbound_static_or_declared"] > 0 for r in rows)}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("linked", "pyan_candidates", "historic_csv", "review_json", "checkout", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    graph = read(args.linked / "graph.json")
    if graph["repository"] != "Blummer92/agent-os":
        raise ValueError("expected the public Agent OS source graph")
    candidates = read(args.pyan_candidates)
    if graph["head_sha"] != candidates["head_sha"]:
        raise ValueError("candidate inventory and graph revisions differ")
    source_rows, unknown = draw_views(graph, args.linked, args.output)
    result = reconcile(graph, args.historic_csv, read(args.review_json), args.checkout, args.output)
    result.update(source_sha=graph["head_sha"], graph_nodes=len(graph["nodes"]),
                  graph_relationships=len(graph["edges"]), view_source_rows=source_rows, unknown_hops=unknown,
                  current_scanner_candidates=candidates["candidate_count"],
                  candidate_export_truncated=candidates["truncated"])
    (args.output / "ARCHITECTURE_COUNTS.json").write_text(json.dumps(result, indent=2) + "\n")
    (args.output / "architecture.c4").write_bytes((args.linked / "architecture.c4").read_bytes())
    (args.output / "CURRENT_SCANNER_CANDIDATES.json").write_text(json.dumps(candidates, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()

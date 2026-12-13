"""Directed, read-only Pat-NODE audit. Only explicit dependencies enter the map."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, fields
import json
import os
from pathlib import Path
import sys

import networkx as nx

from graphify.extractors.nod import Flow, extraction, read_flow, resolve_nod
from graphify.nod_events import round_trips

_MODEL = ("OpenAI.", "Anthropic.", "Gemini.", "LLM.", "Mistral.", "Groq.")
_TIMERS = {"Time.Timer", "Time.CronSchedule", "Time.Clock"}


def _cycles(graph):
    """One reproducible, directed witness per cyclic SCC, including self-loops."""
    for group in nx.strongly_connected_components(graph):
        start = min(group)
        if len(group) == 1 and not graph.has_edge(start, start):
            continue
        sub = graph.subgraph(group)
        nxt = min(sub.successors(start))
        witness = [start] + nx.shortest_path(sub, nxt, start)
        yield dict(members=sorted(group), witness=witness)


def _inspect(flow):
    graph = nx.DiGraph()
    ordinary = nx.DiGraph()
    graph.add_nodes_from(flow.nodes)
    ordinary.add_nodes_from(flow.nodes)
    for w in flow.wires:
        a, b = w["source"], w["target"]
        graph.add_edge(a, b)
        if flow.nodes[b]["type"] != "Coll.ForEach" or w["target_port"] != "resultat":
            ordinary.add_edge(a, b)
    models = {n for n, info in flow.nodes.items() if info["type"].startswith(_MODEL)}
    cycles = []
    # Removing iteration returns must never hide a nested independent cycle.
    for cycle in _cycles(graph):
        residual = ordinary.subgraph(cycle["members"])
        feedback = list(_cycles(residual))
        cycle["kind"] = "feedback" if feedback else "iteration"
        cycle["feedback"] = feedback
        cycle["models"] = sorted(models.intersection(cycle["members"]))
        cycles.append(cycle)
    scheduled = []
    if models:
        for name, attrs in flow.nodes.items():
            if attrs["type"] in _TIMERS:
                paths = nx.single_source_shortest_path(graph, name)
                scheduled.extend(paths[m] for m in sorted(models) if m in paths)
    return dict(**asdict(flow), cycles=cycles, scheduled_models=scheduled)


def audit(flows: list[Flow]) -> dict:
    targets = defaultdict(list)
    for flow in flows:
        targets[flow.key].append(flow)
    calls = nx.DiGraph()
    refs, errors = [], []
    for flow in flows:
        for node, info in flow.nodes.items():
            if "reference" not in info:
                continue
            key = info["reference"]
            dep = dict(
                source=flow.file,
                node=node,
                mode=info["mode"],
                reference=key,
                entry=info.get("entry"),
                target=None,
            )
            refs.append(dep)
            if len(targets[key]) != 1:
                errors.append(f"{flow.file}#{node}: {len(targets[key])} matches for {key}")
                continue
            target = targets[key][0]
            if info["mode"] == "declencher" and dep["entry"] and dep["entry"] not in target.nodes:
                errors.append(f"{flow.file}#{node}: missing entry in {key}")
                continue
            dep["target"] = target.file
            if info["mode"] != "supervision":
                calls.add_edge(flow.file, target.file)
    return dict(
        graphs=[_inspect(f) for f in flows],
        references=refs,
        recursion=list(_cycles(calls)),
        errors=errors,
        exchanges=None,
    )


def scan(root: Path, flowspec=False):
    errors, skipped, flows = [], [], []
    if root.is_file():
        paths, base = [root], root.parent
    elif root.is_dir():
        paths, base = [], root

        def walk_error(exc):
            errors.append(f"{exc.filename}: {exc.strerror}")

        for folder, dirs, names in os.walk(root, onerror=walk_error):
            dirs[:] = [
                d for d in dirs if d not in {".git", ".venv", "graphify-out", "node_modules"}
            ]
            for name in names:
                path = Path(folder) / name
                if path.suffix.lower() == ".nod" or (flowspec and path.suffix.lower() == ".json"):
                    paths.append(path)
    else:
        raise ValueError("input does not exist or is not a regular file/directory")
    for path in sorted(paths):
        file = path.relative_to(base).as_posix()
        try:
            if path.is_symlink() or not path.is_file():
                raise ValueError("refusing symlink or non-regular file")
            flow = read_flow(path, file=file)
            if flow is None:
                skipped.append(file)
            else:
                flows.append(flow)
        except (ValueError, OSError) as exc:
            errors.append(f"{file}: {exc}")
    report = audit(flows)
    report["errors"].extend(errors)
    report["skipped"] = skipped
    if not flows:
        report["errors"].append("no readable graphs")
    return report


def graph_json(report):
    """For Graphify MCP: keep the original directed arcs, including parallels."""
    parts, nodes, links = [], [], []
    for i, graph in enumerate(report["graphs"]):
        flow = Flow(**{field.name: graph[field.name] for field in fields(Flow)})
        part = extraction(flow, multigraph=True)
        parts.append(part)
        for node in part["nodes"]:
            node["community"] = i
            nodes.append(node)
        links.extend(part["edges"])
    resolve_nod(parts, nodes, links)
    return dict(directed=True, multigraph=True, graph={}, nodes=nodes, links=links)


def risks(report):
    return (
        bool(report["recursion"])
        or any(
            c["kind"] == "feedback" or c["models"] for g in report["graphs"] for c in g["cycles"]
        )
        or any(pair["repeated"] for pair in report["exchanges"] or [])
    )


def summary(report):
    for g in report["graphs"]:
        print(f"{g['file']}: {len(g['nodes'])} nodes, {len(g['wires'])} wires")
        for cycle in g["cycles"]:
            for part in cycle["feedback"] or [cycle]:
                print(" ", cycle["kind"], "->".join(part["witness"]), "models:", cycle["models"])
        for path in g["scheduled_models"]:
            print("  scheduled model:", "->".join(path))
    for ref in report["references"]:
        print(f"{ref['source']}#{ref['node']} [{ref['mode']}] -> {ref['target'] or '?'}")
    for group in report["recursion"]:
        print("potential recursion:", "->".join(group["witness"]))
    for run in report["exchanges"] or []:
        print(
            "repeated ACKs" if run["repeated"] else "isolated ACK",
            *run["pair"],
            len(run["trips"]),
            "round trips",
        )
    print(
        f"{len(report['graphs'])} graphs, {len(report['skipped'])} unrelated JSON files,"
        f" {len(report['errors'])} errors. Static evidence only; costs not measured."
    )
    for error in report["errors"]:
        print(error, file=sys.stderr)


def main(argv):
    parser = argparse.ArgumentParser(prog="graphify nod", description=__doc__)
    parser.add_argument("path", type=Path, help="NOD file, FlowSpec file or directory")
    parser.add_argument(
        "--flowspec", action="store_true", help="include JSON files in directory scans"
    )
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--graph-json",
        action="store_true",
        help="emit directed Graphify graph.json for MCP on stdout",
    )
    output.add_argument("--json", action="store_true", help="emit full dependency map on stdout")
    parser.add_argument("--events", type=Path, help="offline JSONL with id, ts, from, to, text")
    parser.add_argument("--window", type=int, default=600, help="max gap in seconds per pair")
    parser.add_argument(
        "--fail-on-risk", action="store_true", help="exit 2 on feedback or repeated ACKs"
    )
    args = parser.parse_args(argv)
    if args.events and args.graph_json:
        parser.error("use --json for events; event data is never published to the graph")
    if args.window <= 0:
        parser.error("--window must be positive")
    try:
        report = scan(args.path, args.flowspec)
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.events:
        try:
            report["exchanges"] = round_trips(args.events, args.window)
            report["window_seconds"] = args.window
        except (ValueError, OSError) as exc:
            report["errors"].append(str(exc))
    if args.graph_json:
        if report["errors"]:
            for error in report["errors"]:
                print(error, file=sys.stderr)
            return 1
        print(json.dumps(graph_json(report), ensure_ascii=False, sort_keys=True))
    elif args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        summary(report)
    if report["errors"]:
        return 1
    return 2 if args.fail_on_risk and risks(report) else 0

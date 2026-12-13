"""Read Pat-NODE text and FlowSpec as data. Never evaluate embedded commands."""

from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re

from graphify.ids import _file_stem, decl_salt, make_id

_LIMIT = 32 * 1024 * 1024
_MOTIFS = {"Motif.Instance", "Coll.MapMotif", "Coll.Iterate", "Coll.Reduce"}


@dataclass
class Flow:
    file: str
    key: str
    nodes: dict[str, dict]
    wires: list[dict]


def _identifier(value, where: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[\w.@:/+-]+", value):
        raise ValueError(f"{where}: invalid identifier")
    return value


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json(text, where):
    try:
        return json.loads(text, object_pairs_hook=_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{where}: invalid JSON") from exc


def _node(raw, where):
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected node object")
    name = _identifier(raw.get("id"), where)
    kind = _identifier(raw.get("type"), where)
    info = {"type": kind, "location": where}
    for side in ("inputs", "outputs"):
        if side not in raw:
            continue
        ports = raw[side]
        if not isinstance(ports, list) or not all(isinstance(p, dict) for p in ports):
            raise ValueError(f"{where}: invalid {side}")
        info[side] = [_identifier(p.get("name"), where) for p in ports]
        if len(set(info[side])) != len(ports):
            raise ValueError(f"{where}: duplicate {side}")
    cfg = raw.get("config", {})
    if not isinstance(cfg, dict):
        raise ValueError(f"{where}: invalid config")
    # Only named calls are references. For example, Text.RegexFindAll.motif
    # is a regex, not an invocation. Don't copy prompts, literals or code.
    if kind == "Graph.Reference":
        mode = cfg.get("mode", "supervision")
        if mode not in ("supervision", "declencher"):
            raise ValueError(f"{where}: unsupported Graph.Reference mode")
        info.update(reference=_identifier(cfg.get("graphe"), where), mode=mode)
        if cfg.get("noeud"):
            info["entry"] = _identifier(cfg["noeud"], where)
    elif kind in _MOTIFS:
        motif = _identifier(cfg.get("motif"), where)
        version = _identifier(cfg.get("version"), where)
        info.update(reference=f"{motif}@{version}", mode="motif")
    return name, info


def _split(endpoint, nodes, side, where):
    # Both node ids and port names may contain dots. Never guess when ambiguous.
    if isinstance(endpoint, dict):
        candidates = [(endpoint.get("nodeId"), endpoint.get("port"))]
    elif isinstance(endpoint, str) and len(endpoint) <= 2048:
        candidates = [
            (endpoint[: m.start()], endpoint[m.end() :]) for m in re.finditer(r"\.", endpoint)
        ]
    else:
        candidates = []
    matches = [
        (n, p)
        for n, p in candidates
        if isinstance(n, str)
        and n in nodes
        and isinstance(p, str)
        and p
        and (side not in nodes[n] or p in nodes[n][side])
    ]
    if len(matches) != 1:
        raise ValueError(f"{where}: missing or ambiguous {side} endpoint")
    name, port = matches[0]
    return name, _identifier(port, where)


def _records(text):
    lines = (
        (i, line.strip())
        for i, line in enumerate(text.splitlines(), 1)
        if line.strip() and not line.lstrip().startswith("#")
    )
    _, header = next(lines, (0, ""))
    if not re.fullmatch(r"nod\s+0\.2\s+(motif|graph|graphe)", header):
        raise ValueError("expected nod 0.2 motif, graph or graphe")
    meta = False
    for i, line in lines:
        loc = f"L{i}"
        match line.split(maxsplit=3):
            case ["meta", *_] if not meta:
                if not isinstance(_json(line[4:], loc), dict):
                    raise ValueError(f"{loc}: expected metadata object")
                meta = True
            case ["n", name, kind, attrs]:
                data = _json(attrs, loc)
                if not isinstance(data, dict) or "id" in data or "type" in data:
                    raise ValueError(f"{loc}: invalid node attributes")
                yield loc, {"id": name, "type": kind, **data}
            case ["f", src, ">", rest]:
                dst = rest.split(maxsplit=1)
                if len(dst) > 1 and not isinstance(_json(dst[1], loc), dict):
                    raise ValueError(f"{loc}: invalid wire attributes")
                yield loc, (src, dst[0])
            case _:
                raise ValueError(f"{loc}: invalid NOD record")


def read_flow(path: Path, *, file: str | None = None) -> Flow | None:
    """Return None only for unrelated JSON. No arbitrary JSON enters extraction."""
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("file exceeds 32 MiB")
    text = raw.decode("utf-8-sig").strip()
    key = path.stem
    if path.suffix.lower() == ".json":
        # Some archives store a base64 copy inside files named *.json.
        if text.startswith(("ey", "ew")):
            text = base64.b64decode("".join(text.split()), validate=True).decode("utf-8-sig")
        doc = _json(text, "FlowSpec")
        if not isinstance(doc, dict):
            return None
        if "nom" in doc and isinstance(doc.get("data"), dict):
            key, doc = doc["nom"], doc["data"]
        if "wires" not in doc and not {"nodes", "metadata", "version"} <= doc.keys():
            return None
        if not all(isinstance(doc.get(k), list) for k in ("nodes", "wires")):
            raise ValueError("FlowSpec requires nodes and wires arrays")
        records = [(f"/nodes/{i}", item) for i, item in enumerate(doc["nodes"])]
        for i, wire in enumerate(doc["wires"]):
            if not isinstance(wire, dict):
                raise ValueError(f"/wires/{i}: expected object")
            records.append((f"/wires/{i}", (wire.get("from"), wire.get("to"))))
    else:
        records = _records(text)
    nodes, pending = {}, []
    for loc, record in records:
        if isinstance(record, tuple):
            pending.append((loc, record))
        else:
            name, info = _node(record, loc)
            if name in nodes:
                raise ValueError(f"{loc}: duplicate node id")
            nodes[name] = info
    if not nodes:
        raise ValueError("empty graph")
    wires = []
    for loc, (src, dst) in pending:
        a, out = _split(src, nodes, "outputs", loc)
        b, port = _split(dst, nodes, "inputs", loc)
        wires.append(dict(source=a, source_port=out, target=b, target_port=port, location=loc))
    if not isinstance(key, str) or not key.strip():
        raise ValueError("missing graph name")
    return Flow(file or str(path), key, nodes, wires)


def extraction(flow: Flow, *, multigraph: bool = False) -> dict:
    """Keep independent wires even through Graphify's default simple graph."""
    path = Path(flow.file)
    root = make_id(_file_stem(path))
    if multigraph:
        root = make_id(root, "flow", decl_salt(flow.file))
    nodes, edges = [], []

    def node(uid, label, loc, **attrs):
        nodes.append(
            dict(
                id=uid,
                label=label,
                file_type="code",
                source_file=flow.file,
                source_location=loc,
                **attrs,
            )
        )

    def edge(a, b, relation, loc, **attrs):
        edges.append(
            dict(
                source=a,
                target=b,
                relation=relation,
                confidence="EXTRACTED",
                source_file=flow.file,
                source_location=loc,
                **attrs,
            )
        )

    node(root, path.name, "L1", nod_key=flow.key)
    ids = {}
    for name, info in flow.nodes.items():
        uid = ids[name] = make_id(root, "nod", name, decl_salt(name))
        loc = info["location"]
        node(
            uid,
            f"{name} · {info['type']}",
            loc,
            nod_id=name,
            nod_type=info["type"],
            **{k: v for k, v in info.items() if k not in ("type", "location")},
        )
        edge(root, uid, "contains", loc)
    counts = Counter(frozenset((w["source"], w["target"])) for w in flow.wires)
    for i, w in enumerate(flow.wires):
        src, dst = w["source"], w["target"]
        a, b = ids[src], ids[dst]
        loc = w["location"]
        attrs = dict(source_port=w["source_port"], target_port=w["target_port"])
        if not multigraph and (a == b or counts[frozenset((src, dst))] > 1):
            # Separate intermediate vertices prevent A->B and B->A from
            # overwriting one another. A self-loop needs two to survive too.
            for side in ("out", "in") if a == b else ("out",):
                mid = make_id(root, "wire", str(i), side)
                node(
                    mid,
                    f"{src}.{w['source_port']} → {dst}.{w['target_port']} [{i}:{side}]",
                    loc,
                    nod_wire=i,
                )
                edge(a, mid, "nod_wire", loc, **attrs)
                a = mid
        edge(a, b, "nod_wire", loc, **attrs)
    return {"nodes": nodes, "edges": edges}


def extract_nod(path: Path) -> dict:
    flow = read_flow(path)
    if flow is None:
        raise ValueError("not a NOD graph")
    return extraction(flow)


def resolve_nod(per_file: list[dict], nodes: list[dict], edges: list[dict]) -> None:
    """Resolve only unambiguous references to scanned files; never open a target."""
    files, entries = {}, {}
    for node in nodes:
        if "nod_key" in node:
            files.setdefault(node["nod_key"], []).append(node)
        if "nod_id" in node:
            entries[node["source_file"], node["nod_id"]] = node
    for result in per_file:
        for node in result.get("nodes", []):
            if "nod_id" not in node or "reference" not in node:
                continue
            candidates = files.get(node["reference"], [])
            if len(candidates) != 1:
                continue
            target = candidates[0]
            if node["mode"] == "declencher" and node.get("entry"):
                target = entries.get((target["source_file"], node["entry"]))
                if target is None:
                    continue
            edges.append(
                dict(
                    source=node["id"],
                    target=target["id"],
                    confidence="EXTRACTED",
                    relation="references" if node["mode"] == "supervision" else "calls",
                    source_file=node["source_file"],
                    source_location=node["source_location"],
                    nod_mode=node["mode"],
                )
            )

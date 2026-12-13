"""Offline NOD regression tests. Invented payloads, no production data."""

import base64
import json
from pathlib import Path

import pytest

from graphify import nod
from graphify.extract import extract, _get_extractor
from graphify.extractors import LANGUAGE_EXTRACTORS
from graphify.extractors.nod import extract_nod, read_flow
from graphify.nod_events import round_trips
from graphify.serve import _read_graph
from graphify.validate import validate_extraction


def write(tmp_path, body, name="demo.nod"):
    path = tmp_path / name
    path.write_text("nod 0.2 graphe\nmeta {}\n" + body, encoding="utf-8")
    return path


def test_native_dispatch_and_data_minimization(tmp_path):
    p = write(
        tmp_path,
        """n a-b Time.Timer {"outputs":[{"name":"tick"}]}
n a_b OpenAI.ReponseConversation {"config":{"prompt":"do-not-export"}}
f a-b.tick > a_b.in
""",
    )
    assert _get_extractor(p) is LANGUAGE_EXTRACTORS["nod"] is extract_nod
    data = extract_nod(p)
    assert not validate_extraction(data)
    assert len({n["id"] for n in data["nodes"]}) == 3
    assert "do-not-export" not in json.dumps(data)
    assert data["edges"][-1]["source_location"] == "L5"
    report = nod.scan(tmp_path)
    assert report["graphs"][0]["scheduled_models"] == [["a-b", "a_b"]]
    assert not nod.risks(report)


@pytest.mark.parametrize(
    "entry",
    [
        "n a Op {}\nn a Op {}",
        "n a Op {}\nf a.out > absent.in",
        'n a Op {"outputs":[]}\nf a.out > a.in',
        'n a Op {"a":1,"a":2}',
        "n a Op {}\nn a.b Op {}\nf a.b.c > a.in",
        "n a Graph.Reference {}",
        "n a Motif.Instance {}",
        "n a Op {}\nf a.x > a.y xyz",
        "invalid record",
        "n a Op {}\nmeta {}",
        "n a Op {}\nf a.x < a.y",
    ],
)
def test_incomplete_input_fails_closed(tmp_path, entry, capsys):
    write(tmp_path, entry)
    assert nod.main([str(tmp_path), "--graph-json"]) == 1
    assert not capsys.readouterr().out


def test_dot_names_forward_and_parallel_wires(tmp_path):
    p = write(
        tmp_path,
        """f a.b.port.one > c.in
n a.b A {"outputs":[{"name":"port.one"}]}
n c C {}
f a.b.port.one > c.in2 {"delivery":"at_least_once"}
f c.out > a.b.in
f c.out > c.in
""",
    )
    report = nod.scan(p)
    flow = report["graphs"][0]
    assert flow["wires"][0]["source_port"] == "port.one"
    assert flow["cycles"][0]["members"] == ["a.b", "c"]
    assert nod.risks(report)
    pairs = [frozenset((e["source"], e["target"])) for e in extract_nod(p)["edges"]]
    assert len(set(pairs)) == len(pairs)
    target = tmp_path / "graph.json"
    target.write_text(json.dumps(nod.graph_json(report)))
    g = _read_graph(str(target))
    assert g.is_directed() and g.is_multigraph() and g.number_of_edges() == 6
    assert sorted(
        v["target_port"] for _, _, v in g.edges(data=True) if v["relation"] == "nod_wire"
    ) == ["in", "in", "in", "in2"]


@pytest.mark.parametrize("mode,count", [("declencher", 1), ("supervision", 0)])
def test_real_dispatch_cross_file_references(tmp_path, mode, count):
    a = write(
        tmp_path,
        'n call Graph.Reference {"config":{"graphe":"b","mode":"' + mode + '"}}\n',
        "a.nod",
    )
    b = write(
        tmp_path, 'n call Graph.Reference {"config":{"graphe":"a","mode":"declencher"}}\n', "b.nod"
    )
    report = nod.scan(tmp_path)
    assert len(report["recursion"]) == count
    assert not report["errors"]
    for _ in range(2):
        data = extract([a, b], root=tmp_path, cache_root=tmp_path, parallel=False)
        assert len([e for e in data["edges"] if e.get("nod_mode")]) == 2


def test_only_exact_motif_not_regex_or_nearest_version(tmp_path):
    write(
        tmp_path,
        """n call Coll.MapMotif {"config":{"motif":"f","version":"1.0.0"}}
n filter Text.RegexFindAll {"config":{"motif":"secret"}}
""",
    )
    write(tmp_path, "n x Op {}", "f@1.1.0.nod")
    assert nod.scan(tmp_path)["errors"]
    write(tmp_path, "n x Op {}", "f@1.0.0.nod")
    report = nod.scan(tmp_path)
    assert not report["errors"]
    assert [d["target"] for d in report["references"]] == ["f@1.0.0.nod"]
    assert "secret" not in json.dumps(report)
    (tmp_path / "duplicate").mkdir()
    write(tmp_path / "duplicate", "n x Op {}", "f@1.0.0.nod")
    assert nod.scan(tmp_path)["errors"]


def test_iteration_never_masks_nested_feedback(tmp_path):
    p = write(
        tmp_path,
        """n loop Coll.ForEach {}
n worker Op {}
f loop.item > worker.in
f worker.out > loop.resultat
""",
    )
    assert not nod.risks(nod.scan(p))
    p.write_text(p.read_text() + "f worker.out > worker.in\n")
    report = nod.scan(p)
    assert nod.risks(report)
    assert report["graphs"][0]["cycles"][0]["feedback"][0]["witness"] == ["worker", "worker"]


@pytest.mark.parametrize("encoded", [True, False])
def test_api_flowspec_and_archives(tmp_path, encoded):
    x = {
        "nom": "sample",
        "data": {
            "nodes": [{"id": "x", "type": "Op"}],
            "wires": [
                {"from": {"nodeId": "x", "port": "out"}, "to": {"nodeId": "x", "port": "in"}}
            ],
        },
    }
    payload = json.dumps(x).encode()
    p = tmp_path / "export.json"
    p.write_bytes(base64.b64encode(payload) if encoded else payload)
    (tmp_path / "unrelated.json").write_text('{"nodes":[]}')
    assert read_flow(p).key == "sample"
    assert nod.scan(tmp_path, True)["skipped"] == ["unrelated.json"]
    assert nod.main([str(tmp_path), "--flowspec", "--fail-on-risk"]) == 2


def event(seq, a, b, body="Reçu.", room="one"):
    return json.dumps(
        {
            "id": seq,
            "ts": f"2026-01-01T05:00:{seq:02d}-05:00",
            "de": a,
            "a": [b],
            "texte": body,
            "room": room,
        }
    )


def test_ack_replay_respects_room_direction_dedup_and_delay(tmp_path):
    p = tmp_path / "events.jsonl"
    records = [
        event(1, "A", "B"),
        event(2, "A", "C"),
        event(3, "B", "A", "quota"),
        event(4, "C", "A", "quota"),
        event(5, "A", "B", "REÇU !"),
        event(6, "A", "C"),
        event(7, "C", "A", "quota"),
        event(8, "B", "A", "quota"),
        event(9, "A", "B", "Reçu. Check the graph."),
        event(10, "B", "A", "ok"),
        event(11, "A", "C"),
        event(12, "C", "A", "ok", "other"),
    ]
    p.write_text("\n".join(reversed(records + records)), encoding="utf-8")
    result = round_trips(p)
    assert [len(e["trips"]) for e in result] == [2, 2]
    assert all(e["repeated"] for e in result)
    assert "quota" not in json.dumps(result)
    assert not any(e["repeated"] for e in round_trips(p, 1))
    write(tmp_path, "n x Op {}")
    assert nod.main([str(tmp_path), "--events", str(p), "--fail-on-risk"]) == 2


def test_invalid_or_conflicting_events(tmp_path):
    p = tmp_path / "events.jsonl"
    p.write_text(event(1, "A", "B") + "\n" + event(1, "B", "A"))
    with pytest.raises(ValueError, match="conflicting"):
        round_trips(p)
    p.write_text(event(1, "A", "B").replace("-05:00", ""))
    with pytest.raises(ValueError, match="timezone"):
        round_trips(p)

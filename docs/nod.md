# NOD and FlowSpec

The native extractor reads Pat-NODE text without executing nodes. Use the
dedicated audit for an exact directed multigraph, cyclic regions and optional
offline message evidence. Install this fork with Python 3.12 and
`python -m pip install -e '.[mcp]'` inside a virtual environment.

## Index and inspect

```sh
graphify extract ./flows --code-only --force
graphify nod ./flows
graphify nod ./flows --flowspec --json > audit.json
graphify nod ./flows --flowspec --graph-json > candidate.json
graphify-mcp --transport stdio --graph candidate.json
```

Write to a **new file outside the input**. Check the exit status before using it.
Never redirect stdout onto a serving graph. A failed command can leave an empty
file. The first command is normal Graphify extraction, including any other
supported code. The last three commands use a separate NOD-only corpus. The
audit and the MCP graph have different schemas. Neither command connects to a
running workflow engine.

- A text file starts with `nod 0.2 motif`, `nod 0.2 graphe` or `nod 0.2 graph`.
  Records are one per line. Blank and hash-comment lines are ignored.
- For directories, opt in to FlowSpec JSON with `--flowspec`. Direct JSON
  input works without it. Accepts nodes/wires objects, API envelopes with
  nom/data and base64-wrapped JSON archives. Use one canonical copy per graph.
  Limits are 32 MiB per file, strict UTF-8 with optional BOM. Unknown text
  records, duplicate identifiers, invalid endpoints, ambiguous dotted names and
  unsupported versions fail the NOD audit. Declared ports are checked when
  present. Generic JSON is listed in skipped. The scanner skips .git, .venv,
  node_modules and graphify-out. Use a curated staging folder, not a home directory.
- Each wire retains direction, both ports and its source line or JSON pointer.
  The generic simple graph inserts wire vertices where edges would collapse.
  The MCP export uses one vertex per file and operation, one contains link per
  operation, one directed link per wire and resolved reference edges. Its
  community numbers group operations by file. Config literals and scripts are
  excluded. Identifiers, source paths and report data can still be sensitive.
- Cross-file keys are file stems or API names. Graph.Reference supervision is
  visible but does not trigger recursion. Mode declencher follows the named
  graph and checks an explicit entry. Motif.Instance and Coll.MapMotif, Reduce
  and Iterate resolve exact name@version. An unavailable or ambiguous reference
  makes the audit incomplete. Use a fresh full scan after renames.
- Static analysis uses directed strongly connected components, including
  self-loops, with one example path per component. Removing only the returns to
  Coll.ForEach.resultat distinguishes likely iterations from residual feedback.
  An iteration is not a proof of termination. File-level recursion is potential,
  not proof of reachability. Timer-to-model paths within one graph are reported
  separately. Provider classification uses type prefixes (OpenAI, Anthropic,
  Gemini, LLM, Mistral, Groq). No inference about dynamic files, queues,
  arbitrary scripts or actual API spend is made.

```text
nod 0.2 graphe
meta {}
n tick Time.Timer {}
n model LLM.Generate {}
f tick.out > model.in
f model.out > tick.in
```

## Message evidence

```sh
graphify nod ./flows --events log.jsonl --window 600 --fail-on-risk --json > review.json
```

Use a private, bounded export. One directed message per line. Timestamp must
have an offset. Recipient may also be an array. French de/a/texte are accepted.

```jsonl
{"id":1,"ts":"2026-01-01T10:00:00Z","from":"A","to":"B","text":"Reçu.","room":"demo"}
{"id":2,"ts":"2026-01-01T10:00:01Z","from":"B","to":"A","text":"Limit","room":"demo"}
```

An isolated standalone acknowledgement followed by a reverse message is one
round trip. Two or more in the same room and unordered pair within the gap
limit are flagged. The gap applies to the reply and between consecutive trips.
Records are time-sorted, deduplicated by room and ID, and matched at most once
per pair. The report contains IDs, participants and UTC times but omits bodies.
A reverse message is a correlation, not proof of causality or a charge. No
events are published into the MCP graph. Account for missing intervals, failed
calls and retries separately in production telemetry.

Exit 0 means parsed (not necessarily safe), 1 means an incomplete audit or
input error, 2 with --fail-on-risk signals non-iteration feedback, a cyclic
region involving a recognized model, potential call recursion or repeated ACK
round trips. Argument errors also exit 2; check for a valid report. Periodic
model reachability alone is advisory. Review the output before publication.

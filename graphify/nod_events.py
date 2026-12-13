"""Offline correlation of directed acknowledgements. No raw message retention."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
import re
import unicodedata

_ACK = re.compile(r"(?:@[^\s]+\s+)?re[çc]u[.!…\s]*(?:\[[0-9a-f-]{36}\])?", re.I)


def _event(item):
    if not isinstance(item, dict):
        raise ValueError
    source = item.get("from", item.get("de"))
    dest = item.get("to", item.get("a"))
    body = item.get("text", item.get("texte", item.get("body")))
    msg_id = item.get("id")
    if not isinstance(msg_id, (str, int)) or not str(msg_id).strip():
        raise ValueError
    stamp = datetime.fromisoformat(item["ts"])
    if stamp.utcoffset() is None or not isinstance(body, str):
        raise ValueError
    targets = [dest] if isinstance(dest, str) else dest
    room = item.get("room", "")
    if not isinstance(targets, list) or not targets or not isinstance(room, str):
        raise ValueError
    if not all(isinstance(x, str) and x.strip() for x in [source, *targets]):
        raise ValueError
    body = unicodedata.normalize("NFKC", body).strip().replace("\u200b", "")
    return (
        stamp.astimezone(timezone.utc),
        room,
        str(msg_id),
        source,
        tuple(sorted(set(targets))),
        bool(_ACK.fullmatch(body)),
    )


def round_trips(path, window=600):
    """Match a standalone ACK to the next reverse edge, once, in the same room."""
    unique = {}
    with path.open(encoding="utf-8-sig") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                event = _event(json.loads(line))
            except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
                raise ValueError(f"events L{line_no}: invalid record or missing timezone") from exc
            key = event[1:3]
            if unique.setdefault(key, event) != event:
                raise ValueError(f"events L{line_no}: conflicting message id")
    if not unique:
        raise ValueError("empty events file")

    pending, runs = {}, defaultdict(list)
    for stamp, room, mid, sender, targets, ack in sorted(unique.values(), key=lambda e: e[0]):
        for dest in targets:
            if sender == dest:
                continue
            pair = room, *sorted([sender, dest])
            prev = pending.pop(pair, None)
            if prev and prev[0] == dest and 0 <= (stamp - prev[1]).total_seconds() <= window:
                episodes = runs[pair]
                if not episodes or (prev[1] - episodes[-1][-1][0]).total_seconds() > window:
                    episodes.append([])
                episodes[-1].append(
                    (
                        stamp,
                        dict(
                            sender=dest,
                            ack_id=prev[2],
                            reply_id=mid,
                            sent=prev[1].isoformat(),
                            replied=stamp.isoformat(),
                        ),
                    )
                )
            elif ack:
                pending[pair] = (sender, stamp, mid)

    return [
        dict(room=room, pair=[a, b], repeated=len(run) >= 2, trips=[trip for _, trip in run])
        for (room, a, b), episodes in sorted(runs.items())
        for run in episodes
    ]

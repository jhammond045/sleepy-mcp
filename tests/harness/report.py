"""Turn summary files into a Markdown table or a repeatable host fingerprint."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

ROOTS = "notifications/roots/list_changed"


def joined(values):
    return ", ".join(sorted(set(values)))


def read(paths):
    for path in paths:
        report = json.loads(path.read_text())
        for row in report["cases"]:
            yield report, row


def fingerprint(paths, host):
    """Keep all observed patterns, excluding timings, PIDs and per-request IDs."""
    patterns = defaultdict(list)
    for report, row in read(paths):
        if row["host"] != host or row["tier"] != "session" or row["variant"] != "default":
            continue
        sessions = row["sessions"]
        profiles = sessions["cold"]["profiles"]
        # agy sends roots/list_changed at racy points around discovery, so its position is not kept.
        pattern = dict(version=report["versions"][host], profiles=[sorted(p) for p in profiles],
                       methods={phase: " ".join(m for m in s["methods"] if m != ROOTS)
                                for phase, s in sessions.items()},
                       era=[s["era"] for s in sessions.values()],
                       starts=[s["starts"] for s in sessions.values()],
                       acks=[s["acks"] for s in sessions.values()],
                       echo=sessions["call"]["tool_result_ok"], errors=row["errors"],
                       profile_churn=row["profile_churn"])
        variants = patterns[row["server"]]
        if pattern not in variants:
            variants.append(pattern)
    if not patterns:
        raise ValueError(f"no default session rows for {host}")
    print(json.dumps({k: sorted(v, key=str) for k, v in patterns.items()}, sort_keys=True, indent=2))


def matrix(paths):
    groups = defaultdict(list)
    for report, row in read(paths):
        host = row["host"]
        name = host + (" (forced 2026)" if row["variant"] == "2026" else "")
        key = (report["launcher"], report["date"], name, report["versions"][host],
               row["tier"], row["server"])
        groups[key].append(row)
    print("| Host | Version | Date (UTC) | Tier | Server | Era | Listen / ack | Starts | Echo | Clean | Isolated | Pass | Notes |")
    print("|" + " --- |" * 13)
    for (_, date, host, version, tier, server), rows in groups.items():
        phases = [row["sessions"] for row in rows]
        sessions = [s for p in phases for s in p.values()]
        counts = Counter("/".join(str(s["starts"]) for s in p.values()) for p in phases)
        starts = ", ".join(f"{n}× {key}" for key, n in counts.items())
        era = joined(s["era"] for s in sessions)
        listens = joined(f"{s['listens']}/{s['acks']}" for s in sessions)
        clean = sum(not s["strays"] and s["host_exit"] == 0 and
                    s["server_exits"] == [0] * s["starts"] for s in sessions)
        iso = sum(s["canary_ok"] for s in sessions)
        echo = (f"{sum(p['call']['tool_result_ok'] for p in phases)}/{len(rows)}"
                if tier == "session" else "—")
        ok = sum(not row["errors"] for row in rows)
        notes = sorted({e for row in rows for e in row["errors"]})
        if any(row["profile_churn"] for row in rows):
            notes.append("profile churn")
        print(f"| {host} | {version} | {date} | {tier} | {server} | {era} | {listens} | {starts} "
              f"| {echo} | {clean}/{len(sessions)} | {iso}/{len(sessions)} | {ok}/{len(rows)} "
              f"| {', '.join(notes)} |")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fingerprint", metavar="HOST")
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    if args.fingerprint:
        fingerprint(args.paths, args.fingerprint)
    else:
        matrix(args.paths)

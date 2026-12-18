"""Serial, mock-only real CLI matrix. See README.md."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

import analyze
from isolation import HERE, PINS, ROOT, installed, locked, sandbox

HOSTS = ["claude", "codex", "pi", "gemini", "agy"]
SERVERS = ["legacy", "dual", "modern", "everything"]


def subset(value, choices):
    selected = value.split(",")
    if not selected or not set(selected) <= set(choices) or len(set(selected)) != len(selected):
        raise argparse.ArgumentTypeError(f"choose one or more of {choices}, comma-separated")
    return selected


def options():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--harness", type=lambda v: subset(v, HOSTS), default=HOSTS)
    p.add_argument("--server", type=lambda v: subset(v, SERVERS), default=SERVERS)
    p.add_argument("--tier", type=lambda v: subset(v, ["session", "connect"]), default=["session"])
    p.add_argument("--pi-2026", action="store_true", help="force pi to use the 2026 revision")
    p.add_argument("--repeat", type=int, default=5)
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument("--report", type=Path)
    p.add_argument("--track-latest", action="store_true",
                   help="draft drift job only: measure different versions, then fail on drift")
    p.add_argument("--real", choices=HOSTS)
    args = p.parse_args()
    if args.real:
        if os.getenv("SLEEPY_HARNESS_REAL") != "1":
            p.error("real mode gated by SLEEPY_HARNESS_REAL=1")
        p.error("real mode is not implemented, no credentials accepted")
    if args.repeat < 1 or not 1 <= args.timeout <= 120:
        p.error("repeat must be positive and timeout must be 1..120")
    if args.report and not args.report.resolve().is_relative_to(ROOT.resolve()):
        p.error(f"reports must stay under {ROOT}")
    return args


def prepare(args):
    if not shutil.which("bwrap") or os.getuid() == 0:
        raise FileNotFoundError("unprivileged bubblewrap is required")
    tools = {h: installed(h) for h in args.harness}
    sdk = None
    if "everything" in args.server:
        sdk = Path(os.getenv("SLEEPY_MCP_SDK", ROOT / "tools/sdk")) / "node_modules"
        info = json.loads((sdk / "@modelcontextprotocol/server-everything/package.json").read_text())
        if info["version"] != PINS["everything"]:
            raise ValueError(f"wrong server-everything version: {info['version']}")
    return tools, sdk


def run(args, tools, sdk):
    date = datetime.now(timezone.utc)
    root = Path(tempfile.mkdtemp(prefix=date.strftime("%Y%m%d-%H%M%S-"), dir=ROOT))
    print(root, flush=True)
    (root / "bin").mkdir()
    binary = root / "bin/sleepy-mcp"
    shutil.copy2(os.getenv("SLEEPY_MCP_BIN", HERE.parents[1] / "python/sleepy_mcp.py"), binary)
    binary.chmod(0o500)
    report = dict(date=date.date().isoformat(), launcher=hashlib.sha256(binary.read_bytes()).hexdigest(),
                  versions={}, drift=[], cases=[])
    for host, (mounts, command) in tools.items():
        deadline = time.monotonic() + 900
        adapter = importlib.import_module("adapters." + host).Adapter()
        version = root / host
        version.mkdir()
        config = dict(host=host, timeout=args.timeout)
        (version / "case.json").write_text(json.dumps(config))
        status = sandbox(version, "version", command, mounts, args.timeout + 10)
        if status.get("host_exit") != 0 or status["strays"] or not status["canary_ok"]:
            raise RuntimeError(f"unsafe or failed version check for {host}: {status}")
        raw = (version / "version/stdout").read_text().strip()
        report["versions"][host] = raw
        print(host, raw, flush=True)
        if re.findall(r"\d+\.\d+\.\d+\S*", raw) != [PINS[host]]:
            if not args.track_latest:
                raise RuntimeError(f"{host} does not match pin {PINS[host]}")
            report["drift"].append(host)
        for tier in args.tier:
            if tier == "connect" and not adapter.connect:
                print("SKIP", host, "has no model-free tool listing")
                continue
            phases = ["cold", "warm"] if tier == "connect" else ["cold", "warm", "call"]
            for server in args.server:
                extra = ["--ro-bind", str(sdk.resolve()), "/mnt/sdk/node_modules"] if server == "everything" else []
                variant = "2026" if host == "pi" and args.pi_2026 else "default"
                for i in range(1, args.repeat + 1):
                    name = f"{host}-{tier}-{server}-{i}"
                    case = root / name
                    case.mkdir()
                    cfg = dict(config, id=name, variant=variant, server=server, tier=tier)
                    (case / "case.json").write_text(json.dumps(cfg))
                    sessions = {}
                    for phase in phases:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(f"{host} exceeded 15 minutes")
                        result = sandbox(case, phase, command, mounts + extra,
                                         min(args.timeout + 10, remaining))
                        if "error" in result or not result["canary_ok"]:
                            raise RuntimeError(f"{name}/{phase} isolation or sandbox error: {result}")
                        sessions[phase] = analyze.session(case / phase, cfg, result, adapter)
                    row = analyze.compare(cfg, sessions)
                    report["cases"].append(row)
                    print(name, [s["starts"] for s in sessions.values()], row["errors"] or "PASS",
                          flush=True)
                    (root / "summary.json").write_text(json.dumps(report, indent=2))
    if args.report and report["cases"]:
        shutil.copyfile(root / "summary.json", args.report)
    return int(bool(report["drift"]) or not report["cases"] or any(r["errors"] for r in report["cases"]))


def main():
    os.umask(0o077)
    args = options()
    with locked():
        try:
            tools, sdk = prepare(args)
        except FileNotFoundError as err:
            print("SKIP harness:", err)
            return int(os.getenv("SLEEPY_HARNESS_REQUIRE") == "1")
        return run(args, tools, sdk)


if __name__ == "__main__":
    sys.exit(main())

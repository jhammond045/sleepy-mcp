"""Run python3 benchmarks/make_chart.py to refresh the site and README charts."""
import json
from html import escape
from math import log10
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / "benchmarks/results.json").read_text())
SERVERS = sorted(DATA["servers"], key=lambda s: -s["direct"]["idle"]["pss_mib"]["median"])
NAMES = {
    "playwright": "Playwright",
    "mcp-remote": "mcp-remote",
    "chrome-devtools": "Chrome DevTools",
    "filesystem": "Filesystem",
    "everything": "Everything",
    "memory": "Memory",
    "time-uvx": "mcp-server-time",
}
SCALE = DATA["multi_agent"]["rows"]
SERIES = [
    ("Direct", "direct_pss_mib"),
    ("25% used", "sleepy_pss_mib_call_frac_0.25"),
    ("10% used", "sleepy_pss_mib_call_frac_0.1"),
    ("No calls", "sleepy_pss_mib_call_frac_0"),
]


def label(x, y, value, anchor="start", kind=""):
    css = f' class="{kind}"' if kind else ""
    return (f'<text x="{x}" y="{y}" text-anchor="{anchor}"{css}>'
            f'{escape(str(value))}</text>')


def bar(x, y, width, kind):
    return f'<rect class="{kind}" x="{x}" y="{y}" width="{width:.2f}" height="7"/>'


def axis(x, width, y, ticks):
    out = [f'<path class="axis" d="M{x} {y}h{width}"/>']
    for pos, value in ticks:
        out.append(f'<path class="axis" d="M{pos:.2f} {y}v5"/>')
        out.append(label(round(pos), y + 21, value, "middle", "tick"))
    return out


def timing(s):
    return (f'{s["direct"]["handshake_s"]["median"]:.2f} s',
            f'{s["sleepy"]["handshake_s"]["median"] * 1000:.0f} ms')


def measured(memory):
    title = "Idle memory · MiB PSS" if memory else "Time to list tools"
    note = ("Bars show medians. Lines show min to max." if memory else
            "Median from launch · logarithmic scale in ms")
    out = [label(12, 23, title, kind="heading"), label(12, 46, note, kind="tick"),
           label(12, 77, "Server", kind="key"), label(270, 77, "Direct", "end", "key"),
           label(371, 77, "Cached", "end", "key"), bar(205, 69, 10, "direct"),
           bar(297, 69, 10, "cached") if memory else
           '<circle class="cached" cx="302" cy="73" r="5"/>']
    # A common zero baseline for memory. Time uses points, never log-length bars.
    unit = 350 / 180

    def time_x(ms):
        return 16 + 350 * log10(ms) / log10(2000)

    for index, s in enumerate(SERVERS):
        y = 104 + index * 48
        out.append(label(12, y, NAMES[s["id"]]))
        if memory:
            values = []
            for mode, kind, dy in [("direct", "direct", 6), ("sleepy", "cached", 16)]:
                pss = s[mode]["idle"]["pss_mib"]
                values.append(f'{pss["median"]:.2f}')
                out.append(bar(16, y + dy, pss["median"] * unit, kind))
                low, high = (16 + pss[k] * unit for k in ("min", "max"))
                if high > 366:
                    raise ValueError("Expand the memory axis")
                out.append(f'<path class="range" d="M{low:.2f} {y+dy-1}v9m0 -4.5'
                           f'H{high:.2f}m0 -4.5v9"/>')
        else:
            values = timing(s)
            a, b = (time_x(s[k]["handshake_s"]["median"] * 1000) for k in ("sleepy", "direct"))
            if not 16 <= a <= b <= 366:
                raise ValueError("Expand the timing axis")
            out += [f'<path class="axis" d="M{a:.2f} {y+14}H{b:.2f}"/>',
                    f'<circle class="cached" cx="{a:.2f}" cy="{y+14}" r="5"/>',
                    f'<rect class="direct" x="{b-5:.2f}" y="{y+9}" width="10" height="10"/>']
        out += [label(270, y, values[0], "end", "value"), label(371, y, values[1], "end", "value")]
    ticks = ([(16 + n * unit, n) for n in (0, 60, 120, 180)] if memory else
             [(time_x(n), n) for n in (1, 10, 100, 1000)])
    return out + axis(16, 350, 430, ticks)


def size(mib):
    return f"{mib / 1024:.1f} GiB" if mib >= 1024 else f"{mib:.0f} MiB"


def computed(rows):
    out = []
    for idx, row in enumerate(rows):
        y = 21 + idx * 148
        n = row["sessions"]
        out.append(label(12, y, f'{n} session{"s" if n != 1 else ""}', kind="heading"))
        for i, (name, key) in enumerate(SERIES):
            width = row[key] / 1024 * 9
            if width > 198:
                raise ValueError("Expand the multi-agent axis")
            line = y + 30 + i * 25
            out += [label(12, line, name), bar(100, line - 9, width, f"level{i}"),
                    label(371, line, size(row[key]), "end", "value")]
    out.append(label(12, 317, "GiB PSS", kind="tick"))
    return out + axis(100, 198, 296, [(100 + 9*n, n) for n in (0, 5, 10, 15, 20)])


def table(caption, headings, rows):
    out = [f"<table><caption>{caption}</caption>", "<thead><tr>" +
           "".join(f'<th scope="col">{h}</th>' for h in headings) + "</tr></thead>", "<tbody>"]
    for name, *values in rows:
        cells = "".join(f'<td data-label="{h}">{v}</td>' for h, v in zip(headings[1:], values))
        out.append(f'<tr><th scope="row">{escape(name)}</th>{cells}</tr>')
    return out + ["</tbody></table>"]


def server_row(s):
    name = s["label"].split(" (")[0]
    if s["id"] == "mcp-remote":
        name += " to fake-http-mcp"
    values = [name + ' ' + s["server_info"]["version"]]
    for mode in ("direct", "sleepy"):
        m = s[mode]["idle"]["pss_mib"]
        values.append(f'{m["median"]:.2f} ({m["min"]:.2f}–{m["max"]:.2f})')
    return values + list(timing(s))


def embed(page, name, panels, height, summary, data):
    lines = ['<div class="plots" aria-hidden="true">']
    for panel in panels:
        lines += [f'  <svg viewBox="0 0 384 {height}">', *("    " + s for s in panel), "  </svg>"]
    lines += ["</div>", f'<details class="data"><summary>{summary}</summary>', *data, "</details>"]
    start = f"<!-- {name}:begin -->"
    end = f"<!-- {name}:end -->"
    before, tail = page.split(start)
    _, after = tail.split(end)
    return before + start + "\n            " + "\n            ".join(lines) + "\n            " + end + after


def main():
    if len(SCALE) != 4 or len(SERVERS) != 7:
        raise ValueError("Adjust the chart layout for the new number of rows")
    measured_panels = [measured(True), measured(False)]
    computed_panels = [computed(SCALE[:2]), computed(SCALE[2:])]
    measured_table = table(
        "Median idle PSS in MiB (min–max) and median time to list tools. "
        "The bridge reports the test server’s version.",
        ["Server and version", "Direct PSS", "Cached PSS", "Direct list", "Cached list"],
        [server_row(s) for s in SERVERS])
    computed_table = table(
        "Computed PSS for eight servers. Percentages count pairs that call a tool.",
        ["Sessions", "Direct", "No calls", "10% used", "25% used"],
        [[str(r["sessions"])] + [size(r[SERIES[i][1]]) for i in (0, 3, 2, 1)] for r in SCALE])
    index = ROOT / "site/index.html"
    page = embed(index.read_text(), "measurements", measured_panels, 462,
                 "Server versions and measured values", measured_table)
    page = embed(page, "sessions", computed_panels, 328, "Computed values by session count", computed_table)
    index.write_text(page)

    # GitHub loads this as a standalone image. Keep the geometry identical to the site.
    out = ['''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 914" width="800" height="914" role="img" aria-labelledby="title desc">
<title id="title">Idle server memory, startup time and multi-agent estimates</title>
<desc id="desc">Measurements for seven servers compare direct launches to warm cache hits. Computed totals assume eight servers per session. Tables and method are in benchmarks/results.md.</desc>
<style>
svg { background: #f6f6fe; }
text { font: 15px system-ui, sans-serif; font-variant-numeric: tabular-nums; fill: #201d42; }
.heading { font-size: 19px; font-weight: 650; }
.key, .value { font-weight: 600; }
.tick { fill: #504e70; font-size: 14px; }
.direct { fill: #7760c5; }
.cached { fill: #8d79cc; }
.level0 { fill: #5943ab; }
.level1 { fill: #7059c0; }
.level2 { fill: #846ecc; }
.level3 { fill: #8d79cc; }
.axis, .range { fill: none; stroke: #857fa6; }
.range { stroke: #201d42; stroke-width: 1.5; }
@media (prefers-color-scheme: dark) {
  svg { background: #101126; }
  text { fill: #f6f5ff; }
  .tick { fill: #c3c4df; }
  .direct { fill: #8f79df; }
  .cached { fill: #7760c5; }
  .level0 { fill: #bcadff; }
  .level1 { fill: #ad9cf7; }
  .level2 { fill: #9d88ed; }
  .level3 { fill: #8f79df; }
  .axis { stroke: #8182a0; }
  .range { stroke: #f6f5ff; }
}
</style>''',
           label(20, 26, f'Measured · Linux x86-64 · {DATA["method"]["runs"]} runs per server', kind="heading"),
           label(20, 545, f'Computed · {SCALE[0]["servers"]} servers per session · GiB PSS', kind="heading"),
           label(20, 570, "Usage is the share of session–server pairs that call a tool through sleepy-mcp.")]
    for y, panels in [(47, measured_panels), (586, computed_panels)]:
        for x, panel in zip((8, 406), panels):
            out += [f'<g transform="translate({x} {y})">', *panel, '</g>']
    (ROOT / "assets/memory-start.svg").write_text("\n".join(out + ["</svg>", ""]))


if __name__ == "__main__":
    main()

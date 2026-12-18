"""Negative controls for claims that need two independent observations."""
import json
from pathlib import Path
import tempfile
import unittest

import analyze


class Analysis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.phase = Path(tmp.name) / "call"
        self.phase.mkdir()
        (self.phase / "stdout").write_text("SLEEPY-DONE")
        self.wire = [
            dict(t=0, direction="in", method="tools/list", version="2026-07-28"),
            dict(t=1, direction="out", method=None, tools=["echo"], digest="123"),
            dict(t=2, direction="in", method="subscriptions/listen", id=4, version="2026-07-28"),
            dict(t=3, direction="out", method="notifications/subscriptions/acknowledged", ack=4),
            dict(t=4, direction="in", method="tools/call", version="2026-07-28",
                 params={"name": "echo", "arguments": {"message": "sleepy-check-42"}}),
        ]
        self.upstream = [dict(event="start", pid=4), self.wire[-1], dict(event="exit", pid=4, code=0)]
        self.mock = dict(tools=["mcp__ev__echo"], result=json.dumps("Echo: sleepy-check-42"))
        self.status = dict(host_exit=0, strays={}, canary_ok=True)

    def score(self):
        for name, frames in [("host", self.wire), ("upstream", self.upstream), ("mock", [self.mock])]:
            (self.phase / (name + ".jsonl")).write_text("".join(json.dumps(f) + "\n" for f in frames))
        cfg = dict(host="pi", server="everything", tier="session")
        return analyze.session(self.phase, cfg, self.status, self)["errors"]

    def final_text(self, stdout):
        return stdout

    def test_only_the_exact_returned_result_counts(self):
        self.assertEqual(self.score(), [])
        for fake in ("", "Echo: sleepy-check-420", "Error returning Echo: sleepy-check-42"):
            self.mock["result"] = json.dumps(fake)
            self.assertIn("missing echo result or final answer", self.score())

    def test_missing_or_extra_upstream_call(self):
        self.upstream.insert(1, self.wire[-1])
        self.assertIn("call count", self.score())
        del self.upstream[1:3]
        self.assertIn("call count", self.score())

    def test_listen_id_and_multiplicity(self):
        self.wire.append(self.wire[3])
        self.assertIn("listen acknowledgement", self.score())
        self.wire.pop()
        self.wire[3]["ack"] = 5
        self.assertIn("listen acknowledgement", self.score())

    def test_stray_nonzero_or_missing_exit(self):
        self.status["strays"] = {"9": "example"}
        self.assertIn("unclean shutdown", self.score())
        self.status["strays"] = {}
        self.upstream[-1]["code"] = -9
        self.assertIn("unclean shutdown", self.score())
        self.upstream.pop()
        self.assertIn("unclean shutdown", self.score())

    def test_normalize_only_ignored_metadata(self):
        info = {"name": "ev", "version": "1"}
        p = {"clientInfo": info, "capabilities": {}, "_meta": {"flag": True}}
        legacy = analyze.profile(dict(method="initialize", params=p))
        self.assertEqual(legacy["clientInfo"], {"name": "ev"})
        self.assertEqual(legacy["_meta"], p["_meta"])
        meta = {"progressToken": 4, "io.modelcontextprotocol/clientInfo": info}
        modern = analyze.profile(dict(method="server/discover", params={"_meta": meta}))
        self.assertNotIn("progressToken", modern)
        self.assertEqual(modern["clientInfo"], {"name": "ev"})


if __name__ == "__main__":
    unittest.main()

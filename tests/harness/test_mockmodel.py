"""Exercise the actual HTTP/SSE endpoints with canned requests, no credentials."""
import http.client
import json
from pathlib import Path
import tempfile
import unittest

from mockmodel import CALL, VALUE, decide, start_mock


def tool(key="text", name="mcp__ev__echo"):
    return dict(name=name, parameters={"type": "object", "properties": {key: {"type": "string"}}})


PROMPT = "SLEEPY-HARNESS:test:call Use the ev echo tool."
RESULT = "echo:" + VALUE
USER = dict(role="user", content=PROMPT)


class Models(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "mock.jsonl"
        self.server = start_mock(self.log)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, **body):
        client = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        self.addCleanup(client.close)
        client.request("POST", path, json.dumps(body), {"Authorization": "not-to-be-logged"})
        response = client.getresponse()
        payload = response.read().decode()
        self.assertEqual(response.status, 200, payload)
        self.assertNotIn("not-to-be-logged", self.log.read_text())
        if response.getheader("Content-Type") == "text/event-stream":
            return [json.loads(s[6:]) if s != "data: [DONE]" else "[DONE]"
                    for s in payload.splitlines() if s.startswith("data: ")]
        return json.loads(payload)

    def result(self):
        row = json.loads(self.log.read_text().splitlines()[-1])
        self.assertEqual(row["decision"], "SLEEPY-DONE")
        self.assertIn(RESULT, row["result"])

    def test_messages(self):
        path = "/v1/messages?beta=true"
        f = tool()
        events = self.post(path, messages=[USER], stream=True,
                           tools=[dict(name=f["name"], input_schema=f["parameters"])])
        self.assertEqual([e["type"] for e in events], ["message_start", "content_block_start",
                         "content_block_delta", "content_block_stop", "message_delta", "message_stop"])
        self.assertEqual(json.loads(events[2]["delta"]["partial_json"]), {"text": VALUE})
        self.assertEqual(events[4]["delta"]["stop_reason"], "tool_use")
        res = dict(type="tool_result", tool_use_id=CALL, content=[dict(type="text", text=RESULT)])
        out = self.post(path, messages=[dict(role="user", content=[res])])
        self.assertTrue(out["content"][0]["text"].startswith("SLEEPY-DONE"))
        self.result()

    def test_responses(self):
        path = "/v1/responses"
        ns = dict(type="namespace", name="mcp__ev", tools=[tool("message", "echo")])
        events = self.post(path, input=[USER], tools=[ns])
        item = events[-2]["item"]
        self.assertEqual(item["namespace"], "mcp__ev")
        self.assertEqual(json.loads(item["arguments"]), {"message": VALUE})
        self.assertEqual(events[-1]["type"], "response.completed")
        out = self.post(path, input=[dict(type="function_call_output", call_id=CALL, output=RESULT)])
        self.assertIn("SLEEPY-DONE", out[-2]["item"]["content"][0]["text"])
        self.result()

    def test_chat(self):
        path = "/v1/chat/completions"
        events = self.post(path, messages=[USER], tools=[{"function": tool()}], stream=True)
        self.assertEqual(events[-1], "[DONE]")
        self.assertEqual(events[0]["choices"][0]["delta"]["tool_calls"][0]["id"], CALL)
        self.assertEqual(events[1]["choices"][0]["finish_reason"], "tool_calls")
        out = self.post(path, messages=[dict(role="tool", content=RESULT)])
        self.assertIn("SLEEPY-DONE", out["choices"][0]["message"]["content"])
        self.result()

    def test_gemini(self):
        path = "/v1beta/models/mock:"
        msg = dict(role="user", parts=[dict(text=PROMPT)])
        events = self.post(path + "streamGenerateContent?alt=sse", contents=[msg],
                           tools=[dict(functionDeclarations=[tool("message", "echo")])])
        part = events[0]["candidates"][0]["content"]["parts"][0]
        self.assertEqual(part["functionCall"]["args"], {"message": VALUE})
        result = {"functionResponse": {"name": "echo", "response": {"output": RESULT}}}
        self.post(path + "generateContent", contents=[{"parts": [result]}])
        self.result()
        self.assertEqual(self.post(path + "countTokens")["totalTokens"], 10)

    def test_lazy_tools_read_the_schema_then_call_through_call_mcp_tool(self):
        """Antigravity (agy) only names MCP tools in its system prompt. A model reads the tool's
        schema file, then calls it through call_mcp_tool; a read result is not a tool result."""
        path = "/v1beta/models/mock:streamGenerateContent?alt=sse"
        text = ("<mcp_servers>\n# other\nLazy:\necho\n# ev\nEager:\nping\nLazy:\nask_client\necho\n"
                "</mcp_servers>\nApp Data Directory: /h/.gemini/antigravity-cli\n")
        system = dict(role="user", parts=[dict(text=text)])
        decl = [dict(name=n, parametersJsonSchema={"type": "object"}) for n in ("read_file", "call_mcp_tool")]
        tools = [dict(functionDeclarations=decl)]
        history = [dict(role="user", parts=[dict(text=PROMPT)])]

        def step(*parts):
            history.extend(dict(role="model", parts=[p]) for p in parts)
            events = self.post(path, contents=history, systemInstruction=system, tools=tools)
            return events[0]["candidates"][0]["content"]["parts"][0]

        read = step()["functionCall"]
        self.assertEqual(read, {"name": "read_file", "args": {"Path": "/h/.gemini/antigravity-cli/mcp/ev/echo.json"}})
        schema = {"name": "echo", "parameters": {"type": "object", "required": ["message"],
                                                 "properties": {"message": {"type": "string"}}}}
        output = "Showing lines 1-1 of 1\n1: " + json.dumps(schema) + "\n(no newline at end of file)"
        call = step({"functionCall": read}, {"functionResponse": {"name": "read_file", "response": {"output": output}}})
        self.assertEqual(call["functionCall"], {"name": "call_mcp_tool", "args": {
            "ServerName": "ev", "ToolName": "echo", "Arguments": {"message": VALUE}}})
        done = step(call, {"functionResponse": {"name": "call_mcp_tool", "response": {"output": RESULT}}})
        self.assertTrue(done["text"].startswith("SLEEPY-DONE"))
        self.result()
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([r["decision"] for r in rows], ["call", "call", "SLEEPY-DONE"])
        self.assertIn("ev/echo", rows[0]["tools"])
        self.assertNotIn("ev/ping", rows[0]["tools"], "an eager tool is offered by its own declaration")
        self.assertEqual(rows[1]["result"], "", "the schema read is not the tool's result")
        # Without the app data directory there is no schema to read, so no call.
        del system["parts"][0]["text"]
        self.assertEqual(decide(dict(contents=history[:1], tools=tools, systemInstruction=system), False)[1],
                         "SLEEPY-NO-TOOL")

    def test_no_call_and_no_spoof(self):
        text = {"messages": [dict(role="user", content=RESULT)], "tools": [tool()]}
        self.assertEqual(decide(text, False)[1], "OK")
        self.assertFalse(decide(text, False)[2]["result"])
        self.assertEqual(decide({"messages": [USER]}, False)[1], "SLEEPY-NO-TOOL")
        self.assertIsNone(decide(dict(text, messages=[USER]), True)[0])
        self.assertEqual(decide(dict(text, messages=[USER], tools=[tool(name="other_echo"), tool()]),
                                False)[0][0], "mcp__ev__echo")

    def test_json_side_call(self):
        schema = {"properties": {"next_speaker": {"type": "string"}, "stop": {"type": "boolean"}}}
        config = dict(responseMimeType="application/json", responseSchema=schema)
        _, text, _ = decide(dict(generationConfig=config), False)
        self.assertEqual(json.loads(text), {"next_speaker": "user", "stop": False})


if __name__ == "__main__":
    unittest.main()

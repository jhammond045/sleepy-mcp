"""Deterministic, loopback-only model fixture. Never persist headers or prompts."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
import time
from urllib.parse import urlsplit

VALUE = "sleepy-check-42"
CALL = "call_sleepy_echo"
# Antigravity (agy) offers MCP tools lazily: read the tool's schema file, then call it via LAZY.
READ = "read_file"
LAZY = "call_mcp_tool"


def offered(tools):
    for t in tools:
        if t.get("type") == "namespace":
            for name, schema, _ in offered(t["tools"]):
                yield name, schema, t["name"]
        elif "functionDeclarations" in t:
            yield from offered(t["functionDeclarations"])
        else:
            f = t.get("function", t)
            if "name" in f:
                yield (f["name"], f.get("parameters") or f.get("input_schema")
                       or f.get("parametersJsonSchema") or {}, None)


def choose(tools):
    matches = []
    for name, schema, namespace in tools:
        parts = re.split("[^a-z0-9]+", name.lower())
        if parts[-1] != "echo":
            continue
        props = schema.get("properties", {})
        strings = [k for k, v in props.items() if v.get("type", "").lower() == "string"]
        keys = [k for k in schema.get("required", []) if k in strings]
        if not keys:
            keys = [next((k for k in ("message", "text", "input") if k in props),
                         strings[0] if strings else "text")]
        matches.append(("ev" in parts, (name, {k: VALUE for k in keys}, namespace)))
    return max(matches, key=lambda item: item[0])[1] if matches else None


def lazy(body):
    """Antigravity lists MCP tools in its system prompt and offers them through call_mcp_tool.

    Returns the app data directory and the lazily loaded (server, tool) pairs."""
    system = body.get("systemInstruction") or {}
    parts = system.get("parts", []) if isinstance(system, dict) else []
    text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict))
    block = re.search(r"<mcp_servers>(.*?)</mcp_servers>", text, re.S)
    home = re.search(r"^App Data Directory: (/\S+)$", text, re.M)
    pairs, server, mode = [], None, None
    for line in (block.group(1).splitlines() if block else []):
        if line.startswith("# "):
            server, mode = line[2:].strip(), None
        elif line in ("Eager:", "Lazy:"):
            mode = line[:-1]
        elif server and mode == "Lazy" and re.fullmatch(r"[\w.-]+", line):
            pairs.append((server, line))
    return (home.group(1) if home else None), pairs


def inputs(body):
    """Return actual tool-result fields, the most recent user message and schema reads."""
    items = body.get("messages", body.get("input", body.get("contents", [])))
    if isinstance(items, str):
        return "", items, []
    user = ""
    results = []
    reads = []
    for msg in items:
        content = msg.get("content", msg.get("parts", []))
        if msg.get("role") == "user":
            user = json.dumps(content)
        if msg.get("type") == "function_call_output" and msg.get("call_id") == CALL:
            results.append(msg["output"])
        if msg.get("role") == "tool":
            results.append(content)
        if isinstance(content, list):
            for part in content:
                if part.get("type") == "tool_result":
                    results.append(part["content"])
                if "functionResponse" in part:
                    response = part["functionResponse"]
                    # The mock reads a lazy tool's schema itself before calling it.
                    (reads if response.get("name") == READ else results).append(response["response"])
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in results), user, reads


def minimal(schema):
    if schema.get("enum"):
        return schema["enum"][0]
    if "properties" in schema:
        return {k: ("user" if k in ("next_speaker", "nextSpeaker") else minimal(v))
                for k, v in schema["properties"].items()}
    return {"number": 0, "integer": 0, "array": [], "boolean": False,
            "object": {}}.get(schema.get("type", "").lower(), "")


def schema_of(reads):
    """The JSON object a schema read returned, however the host wraps the file text."""
    for read in reversed(reads):
        for line in result_text(read).splitlines():
            try:
                found = json.loads(line[line.index("{"):])
            except ValueError:
                continue
            if isinstance(found, dict):
                return found.get("parameters") or found.get("inputSchema") or {}
    return None


def result_text(value):
    if isinstance(value, dict):
        return "\n".join(result_text(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(result_text(v) for v in value)
    return value if isinstance(value, str) else ""


def decide(body, issued):
    tools = list(offered(body.get("tools", [])))
    home, pairs = lazy(body)
    result, user, reads = inputs(body)
    names = [n for n, _, _ in tools]
    # A lazy tool counts as offered: the model sees its name and calls it through LAZY.
    target = choose([(s + "/" + t, {}, None) for s, t in pairs]) if home else None
    config = body.get("generationConfig", {})
    fmt = body.get("response_format", {})
    call, text = None, "OK"
    if config.get("responseMimeType") == "application/json" or fmt.get("type", "").startswith("json"):
        schema = (config.get("responseSchema") or config.get("responseJsonSchema")
                  or fmt.get("json_schema", {}).get("schema") or {"type": "object"})
        text = json.dumps(minimal(schema))
    elif result:
        text = "SLEEPY-DONE " + result[:80]
    elif reads and target and LAZY in names:
        # Second step, as a model does: call the tool with arguments from the schema it read.
        schema = schema_of(reads)
        found = choose([(target[0], schema, None)]) if schema is not None else None
        if found:
            server, tool = target[0].split("/", 1)
            call = (LAZY, dict(ServerName=server, ToolName=tool, Arguments=found[1]), None)
        else:
            text = "SLEEPY-NO-SCHEMA"
    elif not issued and re.search(r"SLEEPY-HARNESS:[^:\s]+:call\b", user):
        call = choose(tools)
        if not call and target and {READ, LAZY} <= set(names):
            server, tool = target[0].split("/", 1)
            call = (READ, {"Path": "%s/mcp/%s/%s.json" % (home, server, tool)}, None)
        if not call:
            text = "SLEEPY-NO-TOOL"
    return call, text, {"tools": names + [s + "/" + t for s, t in pairs], "result": result,
                        "decision": "call" if call else text.split(" ")[0]}


def anthropic(model, call, text, stream):
    reason = "tool_use" if call else "end_turn"
    usage = dict(input_tokens=10, output_tokens=5)
    message = dict(id="msg_sleepy", type="message", role="assistant", model=model,
                   content=[], stop_reason=None, stop_sequence=None, usage=usage)
    if call:
        block = dict(type="tool_use", id=CALL, name=call[0], input=call[1])
        delta = dict(type="input_json_delta", partial_json=json.dumps(call[1]))
    else:
        block = dict(type="text", text=text)
        delta = dict(type="text_delta", text=text)
    if not stream:
        return dict(message, content=[block], stop_reason=reason)
    initial = dict(block, input={}) if call else dict(block, text="")
    return [dict(type="message_start", message=message),
            dict(type="content_block_start", index=0, content_block=initial),
            dict(type="content_block_delta", index=0, delta=delta),
            dict(type="content_block_stop", index=0),
            dict(type="message_delta", delta=dict(stop_reason=reason, stop_sequence=None), usage=usage),
            dict(type="message_stop")]


def responses(model, call, text):
    rid = "resp_" + str(time.monotonic_ns())
    response = dict(id=rid, object="response", model=model, status="in_progress",
                    created_at=int(time.time()), output=[])
    if call:
        item = dict(type="function_call", id="fc_sleepy", call_id=CALL, name=call[0],
                    arguments=json.dumps(call[1]), status="completed")
        if call[2]:
            item["namespace"] = call[2]
    else:
        item = dict(type="message", id="msg_sleepy", role="assistant", status="completed",
                    content=[dict(type="output_text", text=text, annotations=[])])
    usage = dict(input_tokens=10, output_tokens=5, total_tokens=15)
    events = [dict(type="response.created", response=response),
              dict(type="response.output_item.added", output_index=0,
                   item=dict(item, status="in_progress", **({"arguments": ""} if call else {"content": []})))]
    if not call:
        events.append(dict(type="response.output_text.delta", item_id=item["id"],
                           output_index=0, content_index=0, delta=text))
    events.extend([dict(type="response.output_item.done", output_index=0, item=item),
                   dict(type="response.completed", response=dict(response, status="completed",
                                                                 output=[item], usage=usage))])
    return [dict(event, sequence_number=i) for i, event in enumerate(events)]


def chat(model, call, text, stream):
    info = dict(id="chatcmpl-sleepy", model=model, created=int(time.time()))
    message = dict(role="assistant", content=text)
    if call:
        fn = dict(name=call[0], arguments=json.dumps(call[1]))
        tool = dict(id=CALL, type="function", function=fn)
        if stream:
            tool["index"] = 0
        message.update(content=None, tool_calls=[tool])
    reason = "tool_calls" if call else "stop"
    if not stream:
        return dict(info, object="chat.completion",
                    choices=[dict(index=0, message=message, finish_reason=reason)])
    return [dict(info, object="chat.completion.chunk",
                 choices=[dict(index=0, delta=d, finish_reason=r)])
            for d, r in ((message, None), ({}, reason))] + ["[DONE]"]


def gemini(call, text, stream):
    part = {"functionCall": dict(name=call[0], args=call[1])} if call else {"text": text}
    content = dict(role="model", parts=[part])
    usage = dict(promptTokenCount=10, candidatesTokenCount=5, totalTokenCount=15)
    data = dict(candidates=[dict(content=content, index=0, finishReason="STOP")], usageMetadata=usage)
    return [data] if stream else data


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.handle_body({})

    def do_POST(self):
        self.handle_body(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

    def handle_body(self, body):
        start = time.monotonic()
        path = urlsplit(self.path).path
        model = body.get("model", path.split("/models/")[-1].split(":")[0]
                         if "/models/" in path else "mock-1")
        stream = body.get("stream", False)
        status = 200
        record = {"decision": "metadata"}
        if path.endswith("/models"):
            data = dict(object="list", data=[dict(id=model, object="model")],
                        models=[dict(name="models/" + model)])
        elif path.endswith(("/count_tokens", ":countTokens")):
            data = dict(input_tokens=10, totalTokens=10)
        elif path.endswith(("/messages", "/responses", "/chat/completions",
                            ":generateContent", ":streamGenerateContent")):
            with self.server.lock:
                call, text, record = decide(body, self.server.issued)
                self.server.issued |= bool(call)
            if path.endswith("/messages"):
                data = anthropic(model, call, text, stream)
            elif path.endswith("/responses"):
                data = responses(model, call, text)
            elif path.endswith("/chat/completions"):
                data = chat(model, call, text, stream)
            else:
                data = gemini(call, text, path.endswith(":streamGenerateContent"))
        else:
            status, data, record = 404, {"error": "unknown route"}, {"decision": "unknown"}
        system = body.get("system", body.get("instructions", body.get("systemInstruction")))
        record.update(path=path, model=model, system=hashlib.sha256(json.dumps(system).encode()).hexdigest(),
                      elapsed=time.monotonic() - start)
        with self.server.log.open("a") as f:
            f.write(json.dumps(record) + "\n")
        if isinstance(data, list):
            payload = ""
            for event in data:
                if isinstance(event, dict) and "type" in event:
                    payload += "event: " + event["type"] + "\n"
                payload += "data: " + (event if isinstance(event, str) else json.dumps(event)) + "\n\n"
            mime = "text/event-stream"
        else:
            payload, mime = json.dumps(data), "application/json"
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload.encode())))
        self.end_headers()
        self.wfile.write(payload.encode())


def start_mock(log):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.issued = False
    server.lock = threading.Lock()
    server.log = log
    threading.Thread(target=server.serve_forever, args=(.025,), daemon=True).start()
    return server

// Use the caller's isolated npm prefix, never a developer's global modules.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const require = createRequire(process.env.SDK + "/package.json");
const { Client } = require("@modelcontextprotocol/sdk/client/index.js");
const { StdioClientTransport } = require("@modelcontextprotocol/sdk/client/stdio.js");
const { ListRootsRequestSchema, CreateMessageRequestSchema, ElicitRequestSchema,
        ToolListChangedNotificationSchema } = require("@modelcontextprotocol/sdk/types.js");

for (const [server, {command, args, name, input}] of Object.entries(JSON.parse(process.env.CASES))) {
  const client = new Client({name: "interop-ts", version: "1"}, {
    capabilities: {roots: {listChanged: true}, sampling: {}, elicitation: {form: {}}}
  });
  const seen = new Set();
  client.setRequestHandler(ListRootsRequestSchema, async () => {
    seen.add("roots");
    return {roots: [{uri: "file:///tmp", name: "test"}]};
  });
  client.setRequestHandler(CreateMessageRequestSchema, async () => {
    seen.add("sampling");
    return {role: "assistant", model: "stub", content: {type: "text", text: "sampled"}};
  });
  client.setRequestHandler(ElicitRequestSchema, async () => {
    seen.add("elicitation");
    return {action: "decline"};
  });
  client.setNotificationHandler(ToolListChangedNotificationSchema, () => seen.add("list_changed"));
  const pipe = new StdioClientTransport({command, args, env: process.env, stderr: "inherit"});
  try {
    await client.connect(pipe);
    const tools = await client.listTools();
    assert(tools.tools.some(t => t.name === name), name);
    const call = async (tool, params, options) => {
      const result = await client.callTool({name: tool, arguments: params}, undefined, options);
      assert(!result.isError, tool + " " + JSON.stringify(result.content).slice(0, 200));
      assert(result.content.length);
    };
    await call(name, input);
    if (server === "everything") {
      assert((await client.listPrompts()).prompts.length);
      assert((await client.getPrompt({name: "simple-prompt"})).messages.length);
      const resources = await client.listResources();
      assert((await client.readResource({uri: resources.resources[0].uri})).contents.length);
      await client.listResourceTemplates();
      await call("get-roots-list", {});
      await call("trigger-sampling-request", {prompt: "test"});
      await call("trigger-elicitation-request", {});
      await call("trigger-long-running-operation", {duration: 1, steps: 2},
                 {onprogress: () => seen.add("progress")});
      await call("trigger-list-changed", {list: "tools"});
      for (const k of ["roots","sampling","elicitation","progress","list_changed"]) assert(seen.has(k), k);
    }
    console.log("PASS TS", server, ...seen);
  } finally {
    await client.close();
  }
}

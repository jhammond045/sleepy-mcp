from . import Base, write_json


class Adapter(Base):
    name = "pi"
    mock_api = "openai-chat"
    needs = []
    connect = True

    def write_config(self, case, server, variant):
        agent = case.home / ".pi/agent"
        server["exposure"] = "direct"
        if variant == "2026":
            server["protocol"] = "2026-07-28"
        write_json(agent / "mcp.json", {"mcpServers": {"ev": server}})
        provider = dict(baseUrl=case.url + "/v1", api="openai-completions", apiKey="mock",
                        models=[{"id": "mock-1", "name": "Mock"}])
        write_json(agent / "models.json", {"providers": {"mock": provider}})

    def env(self, case):
        return dict(PI_CODING_AGENT_DIR=str(case.home / ".pi/agent"),
                    PI_OFFLINE="1", PI_SKIP_VERSION_CHECK="1")

    def connect_cmd(self, case):
        return [*case.cmd, "mcp", "list", "--json"]

    def session_cmd(self, case, prompt):
        return [*case.cmd, "-p", "--no-session", "--provider", "mock", "--model", "mock-1",
                "--no-context-files", "--no-skills", "--no-prompt-templates", "--offline",
                "--mode", "json", prompt]

    def final_text(self, stdout):
        answers = [e["message"] for e in self.events(stdout) if e.get("type") == "message_end"
                   and e["message"].get("role") == "assistant"]
        return "".join(c.get("text", "") for c in answers[-1]["content"]) if answers else ""

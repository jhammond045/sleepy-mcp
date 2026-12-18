from . import Base, write_json


class Adapter(Base):
    name = "claude"
    needs = []
    mock_api = "anthropic"

    def write_config(self, case, server, variant):
        write_json(case.home / "mcp.json", {"mcpServers": {"ev": server}})

    def env(self, case):
        return dict(CLAUDE_CONFIG_DIR=str(case.home / ".claude"), DISABLE_AUTOUPDATER="1",
                    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", ENABLE_TOOL_SEARCH="false",
                    ANTHROPIC_BASE_URL=getattr(case, "url", ""), ANTHROPIC_API_KEY="mock")

    def session_cmd(self, case, prompt):
        return [*case.cmd, "-p", "--model", "haiku", "--strict-mcp-config", "--mcp-config",
                str(case.home / "mcp.json"), "--allowedTools", "mcp__ev__*",
                "--no-session-persistence", "--output-format", "stream-json", "--verbose", prompt]

    def final_text(self, stdout):
        return next((e.get("result", "") for e in self.events(stdout)
                     if e.get("type") == "result" and not e.get("is_error")), "")

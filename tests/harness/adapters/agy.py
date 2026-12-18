"""Antigravity CLI (`agy`), Gemini CLI's successor: a native binary, run in Gemini API key mode.

That mode is the only one without a sign-in: `modelProvider: "gemini"` in agy's settings plus
GEMINI_API_KEY in the environment, with GOOGLE_GEMINI_BASE_URL pointing at the loopback mock. agy
offers MCP tools lazily: the model reads a tool's schema file, then calls `call_mcp_tool`, which
the mock does too."""
import json

from . import Base, write_json


class Adapter(Base):
    name = "agy"
    needs = []
    mock_api = "gemini"

    def write_config(self, case, server, variant):
        write_json(case.home / ".gemini/config/mcp_config.json", {"mcpServers": {"ev": server}})
        write_json(case.home / ".gemini/antigravity-cli/settings.json", {"modelProvider": "gemini"})

    def env(self, case):
        return dict(GEMINI_API_KEY="mock", GOOGLE_GEMINI_BASE_URL=getattr(case, "url", ""),
                    AGY_CLI_DISABLE_AUTO_UPDATE="true")

    def session_cmd(self, case, prompt):
        # --no-server: an embedded language server, never a shared one that outlives the session.
        return [*case.cmd, "-p", prompt, "--no-server", "--output-format", "json",
                "--dangerously-skip-permissions"]

    def final_text(self, stdout):
        try:
            obj, _ = json.JSONDecoder().raw_decode(stdout.lstrip())
            return obj.get("response", "")
        except ValueError:
            return ""

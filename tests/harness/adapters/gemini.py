import json

from . import Base, write_json


class Adapter(Base):
    name = "gemini"
    mock_api = "gemini"
    eras = ["legacy"]
    connect = True

    def write_config(self, case, server, variant):
        server.update(timeout=30000, trust=True)
        write_json(case.home / ".gemini/settings.json", {
            "mcpServers": {"ev": server}, "telemetry": {"enabled": False},
            "security": {"auth": {"selectedType": "gemini-api-key"}},
            "privacy": {"usageStatisticsEnabled": False}, "general": {"enableAutoUpdate": False},
        })

    def env(self, case):
        empty = "/etc/gemini-cli/empty.json"
        return dict(GEMINI_CLI_HOME=str(case.home), GEMINI_CLI_SYSTEM_SETTINGS_PATH=str(empty),
                    GEMINI_CLI_SYSTEM_DEFAULTS_PATH=str(empty), GEMINI_FORCE_FILE_STORAGE="true",
                    GEMINI_CLI_TRUST_WORKSPACE="true", GEMINI_CLI_NO_RELAUNCH="true",
                    GOOGLE_GEMINI_BASE_URL=getattr(case, "url", ""), GEMINI_API_KEY="mock")

    def connect_cmd(self, case):
        return [*case.cmd, "mcp", "list"]

    def session_cmd(self, case, prompt):
        return [*case.cmd, "-p", prompt, "-m", "gemini-2.5-flash", "--output-format", "json",
                "--approval-mode", "yolo", "--allowed-mcp-server-names", "ev"]

    def final_text(self, stdout):
        try:
            # 0.73 may append context refresh diagnostics after its JSON object.
            obj, _ = json.JSONDecoder().raw_decode(stdout.lstrip())
            return obj.get("response", "")
        except ValueError:
            return ""

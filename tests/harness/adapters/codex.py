import json

from . import Base


class Adapter(Base):
    name = "codex"
    mock_api = "openai-responses"

    def write_config(self, case, server, variant):
        config = case.home / ".codex/config.toml"
        config.parent.mkdir(exist_ok=True)
        env = ", ".join(f"{k} = {json.dumps(v)}" for k, v in server["env"].items())
        config.write_text(f"""
model_provider = "mock"
approval_policy = "never"
cli_auth_credentials_store = "file"
check_for_update_on_startup = false
analytics.enabled = false
feedback.enabled = false

[model_providers.mock]
name = "mock"
base_url = "{case.url}/v1"
wire_api = "responses"
env_key = "MOCK_KEY"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0

[mcp_servers.ev]
command = "{server['command']}"
args = {json.dumps(server['args'])}
env = {{ {env} }}
startup_timeout_sec = 30
required = true
default_tools_approval_mode = "approve"
""")

    def env(self, case):
        (case.home / ".codex").mkdir(exist_ok=True)
        return dict(CODEX_HOME=str(case.home / ".codex"), MOCK_KEY="mock")

    def session_cmd(self, case, prompt):
        return [*case.cmd, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox",
                "read-only", "--json", "-m", "mock-1", prompt]

    def final_text(self, stdout):
        answers = [e["item"]["text"] for e in self.events(stdout)
                   if e.get("type") == "item.completed" and e["item"].get("type") == "agent_message"]
        return answers[-1] if answers else ""

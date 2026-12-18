"""Adapters are configured only inside the namespace. No login or key discovery."""
import json


class Base:
    needs = ["node"]
    eras = ["legacy", "modern"]
    real_env = []
    connect = False

    def version(self, case):
        return [*case.cmd, "--version"]

    def connect_cmd(self, case):
        return None

    def events(self, stdout):
        for line in stdout.splitlines():
            try:
                yield json.loads(line)
            except ValueError:
                continue


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))

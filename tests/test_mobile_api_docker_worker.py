"""Keep the mobile image worker aligned with the Socket.IO application."""
import ast
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MobileApiDockerWorker(unittest.TestCase):
    def test_mobile_runtime_uses_one_threaded_worker(self):
        docker = (ROOT / "Dockerfile.api").read_text()
        cmds = [json.loads(line[4:]) for line in docker.splitlines() if line.startswith("CMD [")]
        self.assertEqual(len(cmds), 1)
        command = cmds[0]
        self.assertEqual(command[:2], ["gunicorn", "mobile_backend_server:app"])
        self.assertEqual(command[command.index("--workers") + 1], "1")
        self.assertEqual(command[command.index("--worker-class") + 1], "gthread")
        self.assertGreaterEqual(int(command[command.index("--threads") + 1]), 2)
        source = ast.parse((ROOT / "mobile_backend_server.py").read_text())
        modes = [
            k.value.value
            for node in ast.walk(source)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "SocketIO"
            for k in node.keywords
            if k.arg == "async_mode" and isinstance(k.value, ast.Constant)
        ]
        self.assertEqual(modes, ["threading"])

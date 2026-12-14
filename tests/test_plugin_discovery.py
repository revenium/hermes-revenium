"""Keep the catalog manifest and the README demo in sync with the plugin."""
import ast
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "skills/revenium/plugins/revenium-classifier"


class DiscoveryTests(unittest.TestCase):
    def test_provides_hooks_matches_registration(self):
        manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
        block = re.search(r"(?m)^provides_hooks:\n((?:  - \w+\n?)+)", manifest)
        if block is None:
            self.fail("Missing provides_hooks list")
        declared = re.findall(r"  - (\w+)", block.group(1))
        tree = ast.parse((PLUGIN / "__init__.py").read_text(encoding="utf-8"))
        hooks = [ast.literal_eval(node.args[0]) for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                 and node.func.attr == "register_hook"]
        self.assertTrue(hooks)
        self.assertCountEqual(declared, hooks)

    def test_guardrail_example(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        command = ["bash", "examples/guardrail.sh"]
        self.assertIn("```bash\n" + " ".join(command) + "\n```", readme)
        result = subprocess.check_output(command, cwd=ROOT, text=True, timeout=30)
        self.assertIn('halted=true  {"action": "block"}', result)
        self.assertIn("```text\n" + result + "```", readme)

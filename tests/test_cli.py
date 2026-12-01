import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from k8s2aca.cli import main
from k8s2aca.engine import convert
from k8s2aca.output import write_bundle
from test_engine import ROOT, deployment


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)

    def invoke(self, args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main(args)

    def test_convert_roundtrip_and_refuse_overwrite(self):
        output = self.path / "result"
        args = ["convert", "--manifests", str(ROOT / "examples" / "hello.yaml"), "-o", str(output)]
        process = subprocess.run([sys.executable, "-m", "k8s2aca", *args], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        report = json.loads((output / "assessment.json").read_text())
        self.assertFalse(report["hasBlockers"])
        self.assertEqual(report["serviceMapping"][0]["targetPort"], 80)
        self.assertEqual(self.invoke(args), 1)
        self.assertEqual(json.loads((output / "assessment.json").read_text()), report)

    def test_blocked_artifacts_are_quarantined_and_assess_has_no_infra(self):
        for command in ("assess", "convert"):
            output = self.path / command
            code = self.invoke([command, "--manifests", str(ROOT / "examples" / "redesign.yaml"),
                                "-o", str(output)])
            self.assertEqual(code, 2)
            self.assertTrue(json.loads((output / "assessment.json").read_text())["hasBlockers"])
            self.assertFalse((output / "infra").exists())
            self.assertEqual((output / "draft" / "infra" / "main.bicep").exists(), command == "convert")

    def test_strict_warnings_and_invalid_input_exit_codes(self):
        self.assertEqual(self.invoke(["convert", "--manifests", str(ROOT / "examples" / "hello.yaml"),
                                     "--strict", "-o", str(self.path / "strict")]), 2)
        invalid = self.path / "invalid.yaml"
        invalid.write_text("invalid: [")
        output = self.path / "invalid-output"
        self.assertEqual(self.invoke(["convert", "--manifests", str(invalid), "-o", str(output)]), 1)
        self.assertFalse(output.exists())

    def test_every_bundle_file_excludes_secret_payload(self):
        from k8s2aca.inputs import parse

        app = deployment()
        app["spec"]["template"]["spec"]["containers"][0]["envFrom"] = [{"secretRef": {"name": "creds"}}]
        secret = parse("apiVersion: v1\nkind: Secret\nmetadata:\n  name: creds\nstringData:\n  token: NEVER-LEAK")[0]
        output = self.path / "secret-bundle"
        write_bundle(output, convert([app, secret]))
        for path in output.rglob("*"):
            if path.is_file():
                self.assertNotIn("NEVER-LEAK", path.read_text(), str(path))
        model = json.loads(next((output / "infra" / "modules").glob("*.json")).read_text())
        self.assertEqual(len(model["secretBindings"]), 1)
        self.assertNotIn("value", model["properties"]["template"]["containers"][0]["env"][0])

    @unittest.skipUnless(shutil.which("helm"), "Helm executable required")
    def test_real_helm_to_bundle_with_values_override(self):
        output = self.path / "helm"
        self.assertEqual(self.invoke(["convert", "--chart", str(ROOT / "examples" / "chart"),
                                     "--release", "shop", "--namespace", "team",
                                     "--set-string", "configuration.greeting=Customer greeting",
                                     "-o", str(output)]), 0)
        report = json.loads((output / "assessment.json").read_text())
        self.assertEqual(len(report["workloads"]), 2)
        models = [json.loads(p.read_text()) for p in (output / "infra" / "modules").glob("*.json")]
        frontend = next(m for m in models if "frontend" in m["name"])
        self.assertEqual(frontend["properties"]["template"]["containers"][0]["env"][0]["value"], "Customer greeting")
        worker = next(m for m in models if "worker" in m["name"])
        self.assertNotIn("ingress", worker["properties"]["configuration"])

    @unittest.skipUnless(os.environ.get("BICEP_CLI"), "Set BICEP_CLI to compile generated infrastructure")
    def test_generated_bicep_compiles_for_apps_jobs_and_secrets(self):
        resources = [deployment()]
        resources[0]["spec"]["template"]["spec"]["containers"][0]["envFrom"] = [{"secretRef": {"name": "creds"}}]
        resources.append({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "creds", "namespace": "default"},
                          "stringData": {"token": "NEVER-LEAK"}})
        resources.append({"apiVersion": "batch/v1", "kind": "Job",
                          "metadata": {"name": "run-once", "namespace": "default"},
                          "spec": {"template": deployment()["spec"]["template"]}})
        output = self.path / "bicep"
        write_bundle(output, convert(resources))
        process = subprocess.run([os.environ["BICEP_CLI"], "build", str(output / "infra" / "main.bicep"),
                                  "--stdout"], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertNotIn("Warning BCP", process.stderr)
        self.assertNotIn("NEVER-LEAK", process.stdout)
        arm = json.loads(process.stdout)
        self.assertEqual(arm["parameters"]["migrationReviewed"]["allowedValues"], [True])


if __name__ == "__main__":
    unittest.main()

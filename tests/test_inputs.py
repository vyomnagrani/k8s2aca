import subprocess
import unittest
from unittest.mock import patch

from k8s2aca.inputs import InputError, parse, render_chart


RESOURCE = "apiVersion: v1\nkind: Pod\nmetadata:\n  name: web\nspec:\n  containers: []"


class InputTests(unittest.TestCase):
    def test_documents_list_and_namespace(self):
        for text in (RESOURCE, "- " + RESOURCE.replace("\n", "\n  "),
                     "apiVersion: v1\nkind: List\nitems:\n- " + RESOURCE.replace("\n", "\n  ")):
            self.assertEqual(parse(text, "customer")[0]["metadata"]["namespace"], "customer")
        self.assertEqual(len(parse(RESOURCE + "\n---\n" + RESOURCE.replace("name: web", "name: api"))), 2)

    def test_duplicate_resource_and_keys_are_rejected(self):
        for text in (RESOURCE + "\n---\n" + RESOURCE, RESOURCE + "\nkind: Deployment",
                     "a: &a [*a]", "not-a-resource", "", "kind: [",
                     RESOURCE + "\nextra: .nan", RESOURCE + "\nextra: !!set {a: null}"):
            with self.subTest(text=text):
                with self.assertRaises(InputError):
                    parse(text)

    def test_parser_error_never_leaks_source_values(self):
        with self.assertRaises(InputError) as error:
            parse("secret: TOP-SECRET\nbroken: [")
        self.assertNotIn("TOP-SECRET", str(error.exception))

    def test_helm_render_is_template_only_and_supports_values_and_capabilities(self):
        with patch("k8s2aca.inputs.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout=RESOURCE.encode(), stderr=b"")
            output = render_chart("chart", ["one.yaml", "two.yaml"], ["x=y"], "release", "team",
                                  "1.32", ["example.org/v1/Thing"], "1.2.3")
            command = run.call_args.args[0]
            self.assertEqual(command[:4], ["helm", "template", "release", "chart"])
            self.assertIn("--include-crds", command)
            self.assertEqual(command.count("--values"), 2)
            self.assertIn("--api-versions", command)
            self.assertEqual(command[command.index("--version") + 1], "1.2.3")
            self.assertNotIn("--enable-dns", command)
            self.assertNotIn("--post-renderer", command)
            self.assertNotIn("--dependency-update", command)
            self.assertEqual(parse(output)[0]["metadata"]["name"], "web")

    def test_helm_failure_and_timeout_are_actionable_and_redacted(self):
        for failure in (FileNotFoundError(), subprocess.TimeoutExpired(["helm"], 120)):
            with patch("k8s2aca.inputs.subprocess.run", side_effect=failure):
                with self.assertRaises(InputError):
                    render_chart("chart", [], [], "r", "default", None, [])
        with patch("k8s2aca.inputs.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"SECRET")
            with self.assertRaises(InputError) as error:
                render_chart("chart", [], [], "r", "default", None, [])
            self.assertNotIn("SECRET", str(error.exception))


if __name__ == "__main__":
    unittest.main()

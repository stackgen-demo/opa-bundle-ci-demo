import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("run_scans", ROOT / "ci" / "run_scans.py")
run_scans = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_scans)

ConfigError = run_scans.ConfigError
UUID = "8ce293d1-fb71-4870-9a06-1297c5ba6b31"


class ConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def load(self, text):
        path = self.dir / "scan.yaml"
        path.write_text(text)
        return run_scans.load_config(path)

    def assert_rejects(self, text, fragment):
        with self.assertRaisesRegex(ConfigError, fragment):
            self.load(text)

    def test_valid_config_applies_defaults(self):
        scans = self.load(
            f"version: 1\nscans:\n  - id: terraform\n    type: tf\n    path: ./terraform\n"
            f"    workspace-id: {UUID}\n"
        )
        self.assertEqual(scans[0]["token_env"], "STACKGEN_TOKEN")
        self.assertEqual(scans[0]["path"], "terraform")
        self.assertIsNone(scans[0]["base_api"])

    def test_template_placeholders_are_rejected(self):
        self.assert_rejects(
            "version: 1\nscans:\n  - id: terraform\n    type: tf\n    path: ./terraform\n"
            "    workspace-id: <terraform-workspace-id>\n",
            "placeholder",
        )

    def test_rejects_unknown_type(self):
        self.assert_rejects(
            "version: 1\nscans:\n  - id: a\n    type: terraform\n    path: ./terraform\n", "type must be"
        )

    def test_rejects_duplicate_ids(self):
        self.assert_rejects(
            "version: 1\nscans:\n"
            "  - id: a\n    type: tf\n    path: ./terraform\n"
            "  - id: a\n    type: k8s\n    path: ./helm\n",
            "duplicate scan id",
        )

    def test_rejects_path_outside_repo(self):
        self.assert_rejects(
            "version: 1\nscans:\n  - id: a\n    type: tf\n    path: ../elsewhere\n", "stay inside the repo"
        )

    def test_rejects_missing_path(self):
        self.assert_rejects(
            "version: 1\nscans:\n  - id: a\n    type: tf\n    path: ./does-not-exist\n", "does not exist"
        )

    def test_rejects_secret_in_file(self):
        self.assert_rejects(
            "version: 1\nscans:\n  - id: a\n    type: tf\n    path: ./terraform\n    token: abc\n",
            "Put secrets in CI variables",
        )

    def test_rejects_http_base_api(self):
        self.assert_rejects(
            "version: 1\nscans:\n  - id: a\n    type: tf\n    path: ./terraform\n"
            f"    base-api: http://ae.dev.stackgen.com\n    workspace-id: {UUID}\n",
            "https",
        )

    def test_rejects_bad_token_env_name(self):
        self.assert_rejects(
            "version: 1\nscans:\n  - id: a\n    type: tf\n    path: ./terraform\n"
            "    token-env: stackgen-token\n",
            "token-env",
        )

    def test_rejects_non_uuid_workspace(self):
        self.assert_rejects(
            "version: 1\nscans:\n  - id: a\n    type: tf\n    path: ./terraform\n"
            "    workspace-id: not-a-uuid\n",
            "UUID",
        )


class ResolveAndBuildTests(unittest.TestCase):
    def scan(self, **overrides):
        base = {
            "id": "terraform",
            "type": "tf",
            "path": "terraform",
            "base_api": None,
            "workspace_id": None,
            "token_env": "STACKGEN_TOKEN",
        }
        base.update(overrides)
        return base

    def test_falls_back_to_environment(self):
        env = {
            "STACKGEN_API_URL": "https://ae.dev.stackgen.com",
            "STACKGEN_WORKSPACE_ID": UUID,
            "STACKGEN_TOKEN": "value-for-test",
        }
        settings = run_scans.resolve(self.scan(), env)
        self.assertEqual(settings["api"], "https://ae.dev.stackgen.com")
        self.assertEqual(settings["workspace"], UUID)

    def test_missing_token_error_names_variable_not_value(self):
        scan = self.scan(base_api="https://ae.dev.stackgen.com", workspace_id=UUID, token_env="MY_TOKEN")
        with self.assertRaisesRegex(ConfigError, "MY_TOKEN") as context:
            run_scans.resolve(scan, {})
        self.assertNotIn("value", str(context.exception))

    def test_build_terraform_command(self):
        settings = {"api": "https://ae.dev.stackgen.com", "workspace": UUID, "token": "t1"}
        command, env, report_dir = run_scans.build_command(
            self.scan(), settings, ROOT, {"PATH": "/bin"}, set()
        )
        self.assertEqual(command[-1], str(ROOT / ".github/actions/tf-governance/scan.sh"))
        self.assertEqual(env["TERRAFORM_PATH"], "terraform")
        self.assertEqual(env["OUTPUT_FILE"], "reports/governance/terraform/scan-results.json")
        self.assertEqual(env["STACKGEN_TOKEN"], "t1")
        self.assertEqual(report_dir, ROOT / "reports/governance/terraform")

    def test_build_helm_command_and_hides_other_tokens(self):
        settings = {"api": "https://ae.dev.stackgen.com", "workspace": UUID, "token": "t2"}
        scan = self.scan(id="helm", type="k8s", path="helm", token_env="STACKGEN_KUBERNETES_TOKEN")
        base_env = {"PATH": "/bin", "STACKGEN_TOKEN": "other-scan-token"}
        command, env, _ = run_scans.build_command(scan, settings, ROOT, base_env, {"STACKGEN_TOKEN"})
        self.assertEqual(command[-1], str(ROOT / ".github/actions/helm-governance/scan.sh"))
        self.assertEqual(env["HELM_PATH"], "helm")
        self.assertEqual(env["STACKGEN_TOKEN"], "t2")
        self.assertNotIn("other-scan-token", env.values())


class SummaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def test_violation_lines_lists_each_violation(self):
        report = self.dir / "scan-results.json"
        report.write_text(
            json.dumps(
                {
                    "violations": [
                        {
                            "severity": "high",
                            "rule_id": "STACKGEN_AWS_SECURITY_GROUP_046",
                            "address": "aws_security_group.app",
                            "message": "Ingress rule should not contain 443.",
                        }
                    ]
                }
            )
        )
        self.assertEqual(
            run_scans.violation_lines(report),
            [
                "  [high] STACKGEN_AWS_SECURITY_GROUP_046 aws_security_group.app: "
                "Ingress rule should not contain 443."
            ],
        )

    def test_violation_lines_empty_when_no_report_or_no_violations(self):
        self.assertEqual(run_scans.violation_lines(self.dir / "missing.json"), [])
        report = self.dir / "scan-results.json"
        report.write_text(json.dumps({"violations": []}))
        self.assertEqual(run_scans.violation_lines(report), [])

    def test_log_tail_keeps_only_last_lines(self):
        log = self.dir / "scan.log"
        log.write_text("\n".join(f"line {i}" for i in range(100)))
        tail = run_scans.log_tail(log)
        self.assertEqual(len(tail), run_scans.TAIL_LINES)
        self.assertEqual(tail[-1], "line 99")


if __name__ == "__main__":
    unittest.main()

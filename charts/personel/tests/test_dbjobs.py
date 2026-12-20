import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


CHART = Path(__file__).resolve().parents[1]
HELM = os.environ.get("HELM_BIN") or shutil.which("helm")

VARIABLES = ["master", "msdb", "DDLEVENTS", "ERSDEVELOPER", "PERSONEL", "PERSONEL_LOGS"]


def render(values=None, namespace="personel", kube_version="1.35.0"):
    if not HELM:
        raise RuntimeError("Install Helm or set HELM_BIN to the Helm executable")
    with tempfile.TemporaryDirectory() as directory:
        overrides = Path(directory) / "values.yaml"
        overrides.write_text(yaml.safe_dump(values or {}), encoding="utf-8")
        result = subprocess.run(
            [
                HELM, "template", "personel", str(CHART),
                "--namespace", namespace, "--kube-version", kube_version,
                "--values", str(overrides),
            ],
            check=True, capture_output=True, text=True, encoding="utf-8",
        )
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def resources(documents, kind):
    return [doc for doc in documents if doc["kind"] == kind]


def named(documents, kind, name):
    return next(
        doc for doc in resources(documents, kind)
        if doc["metadata"]["name"] == name
    )


def container_args(documents, name):
    job = named(documents, "Job", name)
    return job["spec"]["template"]["spec"]["containers"][0]["args"]


class DatabaseJobTests(unittest.TestCase):
    def assert_publish_contract(self, args, source, target):
        self.assertIn(f"/SourceFile:{source}", args)
        self.assertIn(f"/TargetDatabaseName:{target}", args)
        self.assertIn("/TargetTrustServerCertificate:True", args)
        self.assertIn("/SourceTrustServerCertificate:True", args)
        for variable in VARIABLES:
            self.assertTrue(
                any(arg.startswith(f"/Variables:{variable}=") for arg in args),
                f"missing /Variables:{variable}",
            )
        self.assertIn(
            "/p:AdditionalDeploymentContributors=ElektraWebDB.KeepColumnsNotInSource",
            args,
        )
        self.assertIn("/p:AdditionalDeploymentContributorPaths=/personeldb/contributors", args)
        self.assertTrue(
            any(arg.startswith("/p:ExcludeObjectTypes=") for arg in args)
        )

    def test_personel_publish(self):
        documents = render()
        args = container_args(documents, "sql-create-personel")
        self.assert_publish_contract(args, "/personeldb/PERSONEL/PERSONEL.dacpac", "PERSONEL")
        self.assertIn("/Variables:PERSONEL=PERSONEL", args)
        self.assertIn("/Variables:PERSONEL_LOGS=PERSONEL_LOGS", args)

    def test_personel_logs_publish(self):
        documents = render()
        args = container_args(documents, "sql-create-personel-logs")
        self.assert_publish_contract(
            args, "/personeldb/PERSONEL_LOGS/PERSONEL_LOGS.dacpac", "PERSONEL_LOGS"
        )

    def test_hook_order(self):
        documents = render()
        weights = {
            doc["metadata"]["name"]: doc["metadata"]["annotations"]["helm.sh/hook-weight"]
            for doc in resources(documents, "Job")
        }
        self.assertEqual(weights["sql-create-databases"], "-100")
        self.assertEqual(weights["sql-create-personel-logs"], "-85")
        self.assertEqual(weights["sql-create-personel"], "-80")
        self.assertLess(
            int(weights["sql-create-personel-logs"]), int(weights["sql-create-personel"])
        )

    def test_databases_creates_personel_logs(self):
        documents = render()
        args = container_args(documents, "sql-create-databases")
        script = args[args.index("-Q") + 1]
        self.assertIn("CREATE DATABASE PERSONEL", script)
        self.assertIn("CREATE DATABASE PERSONEL_LOGS", script)

    def test_custom_db_names(self):
        documents = render({
            "dbNames": {
                "PERSONEL": "IK",
                "PERSONEL_LOGS": "IK_LOGS",
                "DDLEVENTS": "DDLEVENTS",
                "ERSDEVELOPER": "ERSDEVELOPER",
            }
        })
        personel = container_args(documents, "sql-create-personel")
        self.assertIn("/TargetDatabaseName:IK", personel)
        self.assertIn("/Variables:PERSONEL=IK", personel)
        self.assertIn("/Variables:PERSONEL_LOGS=IK_LOGS", personel)
        logs = container_args(documents, "sql-create-personel-logs")
        self.assertIn("/TargetDatabaseName:IK_LOGS", logs)

    def test_custom_publish_options(self):
        documents = render({"sql": {"publishOptions": ["/p:BlockOnPossibleDataLoss=False"]}})
        args = container_args(documents, "sql-create-personel")
        self.assertIn("/p:BlockOnPossibleDataLoss=False", args)
        self.assertNotIn(
            "/p:AdditionalDeploymentContributors=ElektraWebDB.KeepColumnsNotInSource", args
        )

    def test_run_creation_scripts_false_disables_jobs(self):
        documents = render({"sql": {"runCreationScripts": False}})
        names = {doc["metadata"]["name"] for doc in resources(documents, "Job")}
        self.assertNotIn("sql-create-personel", names)
        self.assertNotIn("sql-create-personel-logs", names)
        self.assertNotIn("sql-create-databases", names)


if __name__ == "__main__":
    unittest.main()

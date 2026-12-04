"""A local Git replacement ref must not change the meaning of a pinned candidate."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import HERE, blobs, git
from project import inspect_project


class CandidateObjectTests(unittest.TestCase):
    def test_discovery_and_test_snapshot_use_original_git_objects(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "repo"
            shutil.copytree(HERE / "sample-project", repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            git(repo, "init", "--template=", "-q")
            git(repo, "add", ".")
            git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "physical baseline")
            base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            source = "src/dispatch/labels.py"
            original = (repo / source).read_bytes()
            replacements = {
                "pyproject.toml": b'[project]\nname = "dispatch"\ndependencies = ["third-party"]\n',
                source: b'def shipping_label(days):\n    return "local replacement"\n',
            }
            for path, body in replacements.items():
                oid = git(repo, "rev-parse", f"{base}:{path}").stdout.decode().strip()
                replacement = git(repo, "hash-object", "-w", "--stdin", data=body).stdout.decode().strip()
                git(repo, "update-ref", f"refs/replace/{oid}", replacement)

            with self.subTest(stage="discovery"):
                self.assertEqual(inspect_project(repo, base)["profile"], "python-unittest")
            with self.subTest(stage="test snapshot"):
                self.assertEqual(blobs(repo, base, [source])[source][0], original)

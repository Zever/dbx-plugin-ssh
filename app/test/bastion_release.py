"""Offline release checks. Use temporary branches, test identities and ephemeral keys only."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "bastion"))


class StableUpdates(unittest.TestCase):
    def test_release_workflow_exists(self):
        self.assertTrue((ROOT / ".github/workflows/bastion.yml").is_file())

    def test_selects_only_official_stable_versions(self):
        import stable_sync as sync
        rows = [{"tag_name": f"ssh-v{x}"} for x in ("0.7.99-beta.2", "0.7.9", "0.7.10")]
        rows += [{"tag_name": "ssh-v0.8.0", "prerelease": True},
                 {"tag_name": "ssh-v1.0.0", "draft": True}, {"tag_name": "other-v3.0.0"}]
        self.assertEqual(sync.latest(rows), "ssh-v0.7.10")
        self.assertEqual(sync.variant("ssh-v0.7.22"), "0.7.23-bastion.1")
        for tag in ("ssh-v1.2.3-beta.1", "v1.2.3", "../main", "ssh-v1.2.3\n", "ssh-v01.2.3"):
            with self.assertRaises(ValueError): sync.variant(tag)

    def test_merge_keeps_local_behavior_and_stops_on_conflict(self):
        import stable_sync as sync
        for conflict in (False, True):
            with tempfile.TemporaryDirectory(dir=HERE) as tmp:
                repo = Path(tmp)
                def git(*args):
                    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
                git("init", "-q", "-b", "main")
                git("config", "user.name", "Local test")
                git("config", "user.email", "test@example.invalid")
                git("config", "core.autocrlf", "false")
                git("config", "core.whitespace", "cr-at-eol")
                def commit(msg):
                    git("add", ".")
                    git("commit", "-qm", msg)
                    return git("rev-parse", "HEAD")
                def version(v):
                    (repo/"manifest.json").write_text(json.dumps({"version":v, "name":"ssh"},indent=2)+"\n")
                    for f in ["backend/Cargo.lock", "backend/Cargo.toml"]:
                        (repo/f).write_text('name = "dbx-plugin-ssh"\nversion = "' + v + '"\n')
                (repo/"backend").mkdir()
                (repo/".github/workflows").mkdir(parents=True)
                (repo/".github/workflows/ci.yml").write_text("ci\n")
                version("0.7.22")
                (repo/"shell").write_text("original\n")
                base = commit("base")
                git("switch","-qc","bastion")
                (repo/"shell").write_text("private variant\n")
                version("0.7.23-bastion.1")
                (repo/".github/workflows/bastion.yml").write_text("trusted\n")
                branch = commit("variant")
                git("switch","-q","main")
                version("0.7.23")
                (repo/"other").write_text("upstream fixes\n")
                (repo/".github/workflows/bastion.yml").write_text("untrusted\n")
                if conflict: (repo/"shell").write_text("changed upstream\n")
                new = commit("upstream")
                git("switch","-q","bastion")
                if conflict:
                    with self.assertRaises(RuntimeError):
                        sync.merge(repo,base,new,"0.7.24-bastion.1")
                    self.assertEqual(git("rev-parse", "HEAD"),branch)
                    self.assertFalse(git("status","--porcelain"))
                    continue
                sync.merge(repo,base,new,"0.7.24-bastion.1")
                self.assertEqual((repo/"shell").read_text(),"private variant\n")
                self.assertEqual((repo/"other").read_text(),"upstream fixes\n")
                self.assertEqual((repo/".github/workflows/bastion.yml").read_text(),"trusted\n")
                self.assertEqual(json.loads((repo/"manifest.json").read_bytes())["version"],"0.7.24-bastion.1")
                self.assertIn('version = "0.7.24-bastion.1"',(repo/"backend/Cargo.lock").read_text())


if __name__=="__main__":
    unittest.main()

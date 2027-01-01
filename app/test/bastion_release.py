"""Offline release checks. Use temporary branches, test identities and ephemeral keys only."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "bastion"))


class StableUpdates(unittest.TestCase):
    def test_session_menu_keeps_rename_but_not_extra_bastion_channels(self):
        import stable_sync as sync
        menu = ''.join(
            f'<button v-if="!localUiMode && !isRdpConnection" class="session-menu-item" '
            f'@click="sessionMenuOpen = false; {action}();">Open</button>\n'
            for action in ("openCopiedSessionTab", "openCommandSessionTab")
        )
        rename = '<button @click="openSessionTitleDialog">Rename</button>\n'
        guarded = menu.replace('v-if="', 'v-if="!bastionMode && ')
        self.assertEqual(sync.align_workbench_guards(guarded, menu, menu + rename),
                         (guarded, guarded, guarded + rename))
        for changed in (menu.replace("openCommandSessionTab", "other"), menu + menu,
                        menu.replace('">Open', '">Changed'), ""):
            with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                sync.align_workbench_guards(guarded, menu, changed)

    def test_download_keeps_serial_guard_and_new_wire_encoding(self):
        import stable_sync as sync
        call = """let lanes = download_lanes_eligible(
            size,
            compression,
            throttle.enabled(),
            crate::preferences::sftp_compat_mode(&self.data_dir),
            latin1 && sftp_name::has_wire_escapes(&remote_path),
        )"""
        local = call.replace("crate::preferences::sftp_compat_mode(&self.data_dir)", "compat")
        guard = "let compat = self.serial_sftp(session_id).await?;\n"
        official = call.replace("latin1", "wire_lane")
        expected = local.replace("latin1", "wire_lane")
        self.assertEqual(sync.align_download_guard(guard + local, call, official),
                         (guard + local, local, expected))
        for ours, theirs in ((local, official), (guard + local, official + official),
                             (guard + local, official.replace("wire_lane", "other")),
                             (guard + local, official.replace("throttle.enabled()", "false"))):
            with self.subTest(theirs=theirs), self.assertRaises(RuntimeError):
                sync.align_download_guard(ours, call, theirs)

    def test_release_workflow_exists(self):
        self.assertTrue((ROOT / ".github/workflows/bastion.yml").is_file())

    def test_selects_only_official_stable_versions(self):
        import stable_sync as sync
        rows = [{"tag_name": f"ssh-v{x}"} for x in ("0.7.99-beta.2", "0.7.9", "0.7.10")]
        rows += [{"tag_name": "ssh-v0.8.0", "prerelease": True},
                 {"tag_name": "ssh-v1.0.0", "draft": True}, {"tag_name": "other-v3.0.0"}]
        self.assertEqual(sync.latest(rows), "ssh-v0.7.10")
        self.assertEqual(sync.variant("ssh-v0.7.25"), "0.7.26-bastion.1")
        self.assertEqual(sync.variant("ssh-v0.7.26"), "0.7.27-bastion.1")
        self.assertEqual(sync.variant("ssh-v1.0.0"), "1.0.1-bastion.1")
        for tag in ("ssh-v1.2.3-beta.1", "v1.2.3", "../main", "ssh-v1.2.3\n", "ssh-v01.2.3"):
            with self.assertRaises(ValueError): sync.variant(tag)

    def test_republish_same_stable_once_and_ignore_beta(self):
        import stable_sync as sync
        stable = {"tag": "ssh-v0.7.25", "sha": "upstream"}
        rows = [{"tag_name": stable["tag"]}, {"tag_name": "ssh-v0.7.26-beta.4", "prerelease": True}]
        env = {"GITHUB_REPOSITORY": sync.FORK, "GITHUB_REF": "refs/heads/bastion", "GITHUB_SHA": "head"}

        def fake_git(repo, *args):
            if args[0] == "fetch":
                self.assertEqual(args[-1], "refs/tags/ssh-v0.7.25")
            if args[0] == "rev-parse":
                return "head" if args[1] == "HEAD" else stable["sha"]
            return "tree"

        with tempfile.TemporaryDirectory(dir=HERE) as tmp, patch.dict(sync.os.environ, env):
            root = Path(tmp)
            (root / sync.TRACK).parent.mkdir(parents=True)
            (root / sync.TRACK).write_text(json.dumps(stable))
            (root / "manifest.json").write_text(json.dumps({"version": "0.7.26-bastion.1"}))
            catalog = root / "catalog/bastion.json"
            catalog.parent.mkdir()
            with patch.object(sync, "ROOT", root), patch.object(sync, "git", fake_git), \
                    patch.object(sync, "gh", side_effect=lambda p: rows if "/releases?" in p else {"commit": {"sha": "head"}}):
                for current, needed in [("0.7.25-bastion.1", "true"), ("0.7.26-bastion.1", "false")]:
                    catalog.write_text(json.dumps({"plugins": [{"latestVersion": current}]}))
                    result = sync.plan()
                    self.assertEqual((result["tag"], result["version"], result["needed"]),
                                     (stable["tag"], "0.7.26-bastion.1", needed))

    def test_merge_keeps_local_behavior_and_stops_on_conflict(self):
        import stable_sync as sync
        monitor = """<button v-if="!localUiMode && canOpenMonitorPanel && toolbarButtonVisible('monitor')" @click="openMonitorPanel">Monitor</button>"""
        guarded = monitor.replace('v-if="', 'v-if="!bastionMode && ')
        split = '<button id="split">Split</button>'
        gap = "unchanged\n" * 8
        for conflict in ("none", "adjacent", "monitor", "elsewhere", "other-file"):
            with self.subTest(conflict=conflict), tempfile.TemporaryDirectory(dir=HERE) as tmp:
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
                vue = repo/"frontend/src/App.vue"
                vue.parent.mkdir(parents=True)
                vue.write_text(monitor+"\n"+gap+"original\n", newline="\n")
                version("0.7.23")
                (repo/"shell").write_text("original\n")
                base = commit("base")
                git("switch","-qc","bastion")
                (repo/"shell").write_text("private variant\n")
                vue.write_text(guarded+"\n"+gap+"bastion\n", newline="\n")
                version("0.7.24-bastion.1")
                (repo/".github/workflows/bastion.yml").write_text("trusted\n")
                branch = commit("variant")
                git("switch","-q","main")
                version("0.7.25")
                button = monitor.replace("openMonitorPanel", "openOther") if conflict=="monitor" else monitor
                tail = "upstream" if conflict=="elsewhere" else "original"
                addition = "" if conflict=="none" else split+"\n"
                vue.write_text(button+"\n"+addition+gap+tail+"\n", newline="\n")
                # The upstream 0.7.25 progress document itself adds a blank line at EOF.
                (repo/"other").write_bytes(b"upstream fixes\n\n")
                (repo/".github/workflows/bastion.yml").write_text("untrusted\n")
                if conflict=="other-file": (repo/"shell").write_text("changed upstream\n")
                new = commit("upstream")
                git("switch","-q","bastion")
                target = sync.variant("ssh-v0.7.25")
                if conflict not in ("none", "adjacent"):
                    with self.assertRaises(RuntimeError):
                        sync.merge(repo,base,new,target)
                    self.assertEqual(git("rev-parse", "HEAD"),branch)
                    self.assertFalse(git("status","--porcelain"))
                    continue
                sync.merge(repo,base,new,target)
                self.assertEqual(vue.read_text(), guarded+"\n"+addition+gap+"bastion\n")
                self.assertEqual((repo/"shell").read_text(),"private variant\n")
                self.assertEqual((repo/"other").read_bytes(),b"upstream fixes\n\n")
                self.assertEqual((repo/".github/workflows/bastion.yml").read_text(),"trusted\n")
                self.assertEqual(json.loads((repo/"manifest.json").read_bytes())["version"],target)
                self.assertIn(f'version = "{target}"',(repo/"backend/Cargo.lock").read_text())


if __name__=="__main__":
    unittest.main()

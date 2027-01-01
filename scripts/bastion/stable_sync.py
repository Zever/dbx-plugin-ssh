"""Build a candidate from a stable upstream tag in a disposable CI checkout."""
import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TRACK = Path("scripts/bastion/upstream.json")
SOURCE = "jinpy666/dbx-plugin-ssh"
FORK = "Zever/dbx-plugin-ssh"
VERSION_FILES = ("manifest.json", "backend/Cargo.toml", "backend/Cargo.lock")
WORKBENCH = "frontend/src/App.vue"
DOWNLOAD = "backend/src/ssh/download_start.rs"
STABLE = re.compile(r"ssh-v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


def number(tag):
    match = STABLE.fullmatch(tag)
    if not match:
        raise ValueError("Not an upstream stable tag")
    return tuple(map(int, match.groups()))


def latest(rows):
    return max((r["tag_name"] for r in rows if not r.get("draft") and not r.get("prerelease")
                and STABLE.fullmatch(r["tag_name"])), key=number)


def variant(tag):
    major, minor, patch = number(tag)
    # DBX ranks a prerelease below the stable build with the same core version.
    # Advance only our package number. The source stays on the selected stable tag.
    return f"{major}.{minor}.{patch + 1}-bastion.1"


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo).decode().strip()


def set_version(path, data, version):
    pattern = (r'(?m)^(\s*"version":\s*")[^"]+(")' if path == "manifest.json"
               else r'(?m)^(name = "dbx-plugin-ssh"\r?\nversion = ")[^"]+(")')
    result, count = re.subn(pattern, lambda m: m[1]+version+m[2], data, count=1)
    if count != 1:
        raise ValueError("Cannot identify package version in " + path)
    return result


def align_workbench_guards(ours, base, theirs):
    # An insertion next to a guarded button is safe only if the upstream
    # button is unchanged and our sole edit on that line is the v-if guard.
    monitor = '''<button v-if="!localUiMode && canOpenMonitorPanel && toolbarButtonVisible('monitor')"'''
    menu = '<button v-if="!localUiMode && !isRdpConnection" class="session-menu-item"'
    buttons = (
        (monitor, '@click="openMonitorPanel"'),
        (menu, '@click="sessionMenuOpen = false; openCopiedSessionTab();"'),
        (menu, '@click="sessionMenuOpen = false; openCommandSessionTab();"'),
    )
    for marker, action in buttons:
        if action not in base:
            continue
        matches = [line for line in base.splitlines(keepends=True) if action in line]
        if len(matches) != 1 or not matches[0].lstrip().startswith(marker):
            raise RuntimeError("Cannot identify original button: " + action)
        original = matches[0]
        guarded = original.replace('v-if="', 'v-if="!bastionMode && ', 1)
        if (ours.count(action) != 1 or theirs.count(action) != 1
                or guarded not in ours.splitlines(keepends=True)
                or original not in theirs.splitlines(keepends=True)):
            raise RuntimeError("Manual merge needed: button changed: " + action)
        base = base.replace(original, guarded, 1)
        theirs = theirs.replace(original, guarded, 1)
    return ours, base, theirs


def align_download_guard(ours, base, theirs):
    # 0.7.26 broadened the filename check from latin1 to all wire encodings.
    # Keep the per-session SFTP guard in the adjacent argument; never select
    # a whole side of the file or substitute other download conditions.
    call = """let lanes = download_lanes_eligible(
            size,
            compression,
            throttle.enabled(),
            crate::preferences::sftp_compat_mode(&self.data_dir),
            latin1 && sftp_name::has_wire_escapes(&remote_path),
        )"""
    serial = call.replace("crate::preferences::sftp_compat_mode(&self.data_dir)", "compat")
    wire = call.replace("latin1", "wire_lane")
    if (base.count(call) != 1 or ours.count(serial) != 1 or theirs.count(wire) != 1
            or ours.count("let compat = self.serial_sftp(session_id).await?;") != 1):
        raise RuntimeError("Manual merge needed: download eligibility changed")
    return ours, base.replace(call, serial, 1), theirs.replace(wire, serial.replace("latin1", "wire_lane"), 1)


def merge(repo, base, new, version):
    # Only normalize version fields and the known, exact bastion guards.
    # Git must still merge every other edit cleanly.
    if git(repo, "status", "--porcelain"):
        raise RuntimeError("Use a clean checkout")
    for tip in ("HEAD", new):
        git(repo, "merge-base", "--is-ancestor", base, tip)
    if git(repo, "merge-base", "HEAD", new) != base:
        raise RuntimeError("Unexpected merge base; review upstream history")
    if git(repo, "diff", "--name-only", base, new, "--", "scripts/bastion", "catalog/bastion.json",
           "app/test/bastion*", ".gitmodules", ".gitattributes"):
        raise RuntimeError("Review changes to reserved paths")
    result = subprocess.run(["git", "merge", "--no-commit", "--no-ff", new], cwd=repo)
    try:
        if result.returncode not in (0, 1):
            raise RuntimeError("Cannot merge stable tag")
        # The fork owns its workflows. Never import upstream changes to them.
        git(repo, "restore", "--source=HEAD", "--staged", "--worktree", "--", ".github")
        conflicts = set(git(repo, "diff", "--name-only", "--diff-filter=U").splitlines())
        unknown = conflicts.difference(VERSION_FILES, {WORKBENCH, DOWNLOAD})
        if unknown:
            raise RuntimeError("Manual merge needed: "+", ".join(sorted(unknown)))
        for filename in sorted(set(VERSION_FILES) | conflicts):
            path = repo / filename
            if path.is_symlink() or not path.is_file():
                raise RuntimeError("Invalid merge input: "+filename)
            if filename in conflicts:
                inputs = [subprocess.check_output(["git","show",f"{ref}:{filename}"],cwd=repo).decode()
                          for ref in ("HEAD", base, new)]
                if filename == WORKBENCH:
                    inputs = align_workbench_guards(*inputs)
                elif filename == DOWNLOAD:
                    inputs = align_download_guard(*inputs)
                else:
                    inputs = [set_version(filename, source, version) for source in inputs]
                with tempfile.TemporaryDirectory() as d:
                    sides = []
                    for source in inputs:
                        side = Path(d) / str(len(sides))
                        side.write_bytes(source.encode())
                        sides.append(side)
                    out = subprocess.run(["git","merge-file","-p",*sides],cwd=repo,stdout=subprocess.PIPE)
                    if out.returncode:
                        raise RuntimeError("Manual merge needed: "+filename)
                    path.write_bytes(out.stdout)
            else:
                path.write_bytes(set_version(filename,path.read_text(encoding="utf8"),version).encode())
            git(repo,"add","--",filename)
        # Check the fork's delta against the selected release. Unmodified
        # upstream whitespace (e.g. progress notes) is not a merge defect.
        subprocess.run(["git", "diff", "--cached", "--check", new], cwd=repo, check=True)
    except Exception:
        subprocess.run(["git", "merge", "--abort"], cwd=repo)
        raise


def gh(path):
    return json.loads(subprocess.check_output(["gh","api",path]))


def plan():
    if os.getenv("GITHUB_REPOSITORY") != FORK or os.getenv("GITHUB_REF") != "refs/heads/bastion":
        raise RuntimeError("Only runs on Zever's bastion branch")
    git(ROOT, "config", "user.name", "github-actions[bot]")
    git(ROOT, "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    if git(ROOT, "rev-parse","HEAD") != os.environ["GITHUB_SHA"]:
        raise RuntimeError("Unexpected checkout")
    if gh(f"repos/{FORK}/branches/bastion")["commit"]["sha"] != os.environ["GITHUB_SHA"]:
        raise RuntimeError("Branch advanced; use a fresh run")
    tracked = json.loads((ROOT/TRACK).read_bytes())
    previous = tracked["tag"]
    tag = latest(gh(f"repos/{SOURCE}/releases?per_page=100"))
    if number(tag) < number(previous):
        raise RuntimeError("Refusing an older upstream release")
    git(ROOT,"fetch","--no-tags",f"https://github.com/{SOURCE}.git","refs/tags/"+tag)
    sha = git(ROOT,"rev-parse","FETCH_HEAD^{commit}")
    version = json.loads((ROOT/"manifest.json").read_bytes())["version"]
    if tag != previous:
        version = variant(tag)
        merge(ROOT, tracked["sha"], sha, version)
        (ROOT/TRACK).write_text(json.dumps({"tag":tag,"sha":sha},indent=2)+"\n",encoding="utf8")
        git(ROOT,"add","--",str(TRACK))
    elif sha != tracked["sha"]:
        raise RuntimeError("Upstream tag was moved")
    if not re.fullmatch(re.escape(variant(tag).rsplit(".",1)[0])+r"\.[1-9]\d*",version):
        raise RuntimeError("Unexpected version for this upstream tag")
    catalog = ROOT / "catalog/bastion.json"
    current = json.loads(catalog.read_bytes())["plugins"][0]["latestVersion"] if catalog.exists() else None
    if current and current != version:
        def order(v):return tuple(map(int,v.replace("-bastion.",".").split(".")))
        if order(current) >= order(version):raise RuntimeError("Refusing a downgrade")
    return {"tree":git(ROOT,"write-tree"),"version":version,"tag":tag,"upstream":sha,
            "needed":"true" if current!=version else "false"}


if __name__ == "__main__":
    args=argparse.ArgumentParser()
    args.add_argument("--archive")
    args.add_argument("--expected-tree")
    options=args.parse_args()
    result=plan()
    if options.expected_tree and result["tree"] != options.expected_tree:
        raise RuntimeError("The merged tree changed since testing")
    if options.archive and result["needed"]=="true":
        git(ROOT,"archive","--format=tar.gz","--output="+options.archive,result["tree"])
    print(result)
    with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf8") as output:
        for key,value in result.items():print(f"{key}={value}",file=output)

"""Publish only a reviewed tree; make the catalog visible after the release is live."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from stable_sync import ROOT, FORK, git, gh


def run(*args):
    subprocess.run(args, check=True, cwd=ROOT)


def push_tree(tree, subject, upstream=None):
    head = git(ROOT,"rev-parse","HEAD")
    parents = ["-p",head]
    if upstream and upstream != head:
        parents += ["-p",upstream]
    commit = git(ROOT,"commit-tree",tree,*parents,"-m",subject)
    run("git","push","origin",f"{commit}:refs/heads/bastion")
    return commit


def publish(out, tree, upstream):
    if os.environ["GITHUB_REPOSITORY"] != FORK or os.environ["GITHUB_REF"] != "refs/heads/bastion":
        raise RuntimeError("Wrong release target")
    if git(ROOT,"write-tree") != tree:
        raise RuntimeError("Candidate changed since testing")
    head=os.environ["GITHUB_SHA"]
    if gh(f"repos/{FORK}/branches/bastion")["commit"]["sha"] != head:
        raise RuntimeError("bastion changed during build")
    doc=json.loads((out/"bastion.json").read_bytes())
    version=doc["plugins"][0]["latestVersion"]
    tag="bastion-v"+version
    base=json.loads((ROOT/"scripts/bastion/upstream.json").read_bytes())
    if base["sha"]!=upstream:raise ValueError("Upstream SHA changed")
    package=out/f"io.dbx.ssh-{version}-windows-x64.dbxp"
    if tree != git(ROOT,"rev-parse","HEAD^{tree}"):
        head=push_tree(tree, "合并官方正式版 "+base["tag"]+" 并保留堡垒机兼容模式",upstream)
    # A published tag is immutable. Never replace a signed package in place.
    existing = subprocess.run(["gh","release","view",tag,"--json","isDraft,targetCommitish"],capture_output=True)
    if existing.returncode == 0:
        draft=json.loads(existing.stdout)
        if not draft["isDraft"] or draft["targetCommitish"]!=head:
            raise RuntimeError("Tag exists; check release and bump the custom revision if needed")
    else:
        run("gh","release","create",tag,"--draft","--target",head,"--title","SSH 堡垒机增强版 "+version,
            "--notes",f"基于 [{base['tag']}](https://github.com/jinpy666/dbx-plugin-ssh/releases/tag/{base['tag']}) 的 Windows x64 定制包。由 Zever 独立签名。请通过自定义插件仓库更新。")
    run("gh","release","upload",tag,str(package),str(out/"bastion.json"),str(out/"SHA256SUMS"),"--clobber")
    run("gh","release","edit",tag,"--draft=false","--latest")
    record=gh(f"repos/{FORK}/releases/tags/{tag}")
    asset=next(x for x in record["assets"] if x["name"]==package.name)
    signed=doc["plugins"][0]["versions"][0]["artifacts"][0]
    if record["draft"] or record["prerelease"] or asset["size"]!=signed["size"] or asset["browser_download_url"]!=signed["url"]:
        raise RuntimeError("Release asset is not ready")
    if asset.get("digest") and asset["digest"]!="sha256:"+signed["sha256"]:
        raise RuntimeError("Published bytes do not match")
    # The tree contains the tested merge plus just the public catalog.
    target=ROOT/"catalog/bastion.json"
    target.parent.mkdir(exist_ok=True)
    shutil.copyfile(out/"bastion.json",target)
    run("git","add","--","catalog/bastion.json")
    new_tree=git(ROOT,"write-tree")
    catalog=git(ROOT,"commit-tree",new_tree,"-p",head,"-m","更新已签名的堡垒机插件目录至 "+version)
    run("git","push","origin",f"{catalog}:refs/heads/bastion")
    # main must always be a pure upstream fast-forward. Divergence never
    # permits a forced push and does not invalidate a verified release.
    if subprocess.run(["git","push","origin",upstream+":refs/heads/main"]).returncode:
        print("::warning::Could not fast-forward main. Check branch protection and upstream changes.")
    print("Published",tag,record["html_url"])


if __name__=="__main__":
    publish(Path(sys.argv[1]),sys.argv[2],sys.argv[3])

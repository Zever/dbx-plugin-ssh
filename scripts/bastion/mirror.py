"""Publish already signed release assets without access to the signing key."""
import argparse
import base64
import copy
import io
import json
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from package import ROOT, KEY, REPO, ID, STORE, digest

PAGES = "https://zever.github.io/dbx-plugin-ssh/"
DIST = "refs/heads/bastion-dist"
CDN_LIMIT = 20_000_000


def release(catalog):
    if catalog["repository"]["id"] != STORE or len(catalog["plugins"]) != 1:
        raise ValueError("Unexpected repository")
    plugin, = catalog["plugins"]
    version = plugin["latestVersion"]
    if not re.fullmatch(r"\d+\.\d+\.\d+-bastion\.[1-9]\d*", version):
        raise ValueError("Invalid custom version")
    info, = plugin["versions"]
    file, = info["artifacts"]
    name = f"{ID}-{version}-windows-x64.dbxp"
    if (plugin["id"] != ID or plugin["publisher"] != "Zever" or info["version"] != version
            or file["target"] != "windows-x64" or file["signingKeyId"] != KEY["keyId"]
            or file["url"] != f"{REPO}/releases/download/bastion-v{version}/{name}"):
        raise ValueError("Unexpected package identity")
    return version, name, file


def validate_signature(payload, version):
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        if len(set(z.namelist())) != len(z.namelist()):
            raise ValueError("Repeated ZIP member")
        checks = z.read("checksums.json")
        signature = json.loads(z.read("signature.json"))
        if signature["algorithm"] != "ed25519" or signature["key_id"] != KEY["keyId"]:
            raise ValueError("Unexpected key")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Ed25519 SubjectPublicKeyInfo containing the pinned public key.
            (root/"key.der").write_bytes(bytes.fromhex("302a300506032b6570032100") + base64.b64decode(KEY["publicKey"], validate=True))
            (root/"checks").write_bytes(checks)
            (root/"signature").write_bytes(base64.b64decode(signature["signature"], validate=True))
            subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", "key.der",
                            "-rawin", "-in", "checks", "-sigfile", "signature"], check=True, cwd=root)
        expected = json.loads(checks)
        hashes = {n: digest(z.read(n)) for n in z.namelist() if n not in ("checksums.json", "signature.json")}
        if expected != {"algorithm": "sha256", "files": hashes}:
            raise ValueError("File checksum mismatch")
        m = json.loads(z.read("manifest.json"))
        if (m["id"], m["version"], m["publisher"]) != (ID, version, "Zever"):
            raise ValueError("Manifest mismatch")


def render(catalog, payload, output):
    doc = copy.deepcopy(catalog)
    version, name, file = release(doc)
    if len(payload) != file["size"] or digest(payload) != file["sha256"]:
        raise ValueError("Release digest mismatch")
    validate_signature(payload, version)
    path = f"packages/{version}/{name}"
    file["url"] = "./" + path
    target = output / path
    target.parent.mkdir(exist_ok=True, parents=True)
    target.write_bytes(payload)
    (output/"bastion.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False)+"\n",encoding="utf8")
    (output/"index.html").write_text(f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>DBX SSH 堡垒机增强版</title>
<style>body{{max-width:46rem;margin:8vh auto;padding:1.5rem;font:17px/1.8 system-ui;color:#20354a}}a{{color:#075985}}code{{overflow-wrap:anywhere}}</style>
<h1>DBX SSH 堡垒机增强版</h1><p>Windows x64 · {version} · Zever 独立签名</p>
<p>在 DBX 插件中心添加自定义仓库 <code>{STORE}</code>，订阅 <a href="bastion.json">{PAGES}bastion.json</a>。</p>
<p><a href="{path}">下载签名安装包</a> · <a href="{REPO}/releases/tag/bastion-v{version}">查看发布记录</a></p>
<p>安装包 SHA-256</p><code>{file['sha256']}</code>
<p>请从受信任的独立渠道核对签名公钥。</p></html>
""",encoding="utf8")


def git(*args, data=None, env=None):
    return subprocess.check_output(["git", *args],cwd=ROOT,input=data,env=env)


def publish(output):
    if os.environ.get("GITHUB_REPOSITORY") != "Zever/dbx-plugin-ssh" or os.environ.get("GITHUB_REF") != "refs/heads/bastion":
        raise RuntimeError("Unexpected repository or branch")
    source = json.loads((ROOT/"catalog/bastion.json").read_bytes())
    version, name, file = release(source)
    if git("rev-parse","HEAD").decode().strip() != git("ls-remote","origin","refs/heads/bastion").decode().split()[0]:
        raise RuntimeError("bastion changed; run again on the current catalog")
    parents = []
    if git("ls-remote","origin",DIST).strip():
        git("fetch","--no-tags","--depth=1","origin",DIST)
        previous = git("rev-parse","FETCH_HEAD").decode().strip()
        parents = ["-p",previous]
        old = json.loads(git("show",previous+":bastion.json"))
        if old["repository"]["id"] != STORE:
            raise RuntimeError("Distribution branch is not managed by this workflow")
        old_version = old["plugins"][0]["latestVersion"]
        old_asset = old["plugins"][0]["versions"][0]["artifacts"][0]
        if old_version == version and old_asset["sha256"] != file["sha256"]:
            raise RuntimeError("Refusing to replace an immutable release")
    with tempfile.TemporaryDirectory() as tmp:
        asset = Path(tmp)/name
        subprocess.run(["gh","release","download","bastion-v"+version,"--repo","Zever/dbx-plugin-ssh",
                        "--pattern",name,"--output",str(asset)],check=True)
        render(source,asset.read_bytes(),output)

    # Keep the previous package accessible while cached clients still use its catalog.
    if parents and old_version == version:
        # A metadata-only refresh must not evict the previous signed package.
        for entry in git("ls-tree", "-r", "--name-only", previous, "--", "packages").decode().splitlines():
            match = re.fullmatch(r"packages/(\d+\.\d+\.\d+-bastion\.[1-9]\d*)/io\.dbx\.ssh-\1-windows-x64\.dbxp", entry)
            if match and match[1] != version:
                prior = git("show", previous+":"+entry)
                validate_signature(prior, match[1])
                (output/entry).parent.mkdir(exist_ok=True, parents=True)
                (output/entry).write_bytes(prior)
    elif parents and re.fullmatch(r"\d+\.\d+\.\d+-bastion\.[1-9]\d*", old_version):
        oldpath = f"packages/{old_version}/{ID}-{old_version}-windows-x64.dbxp"
        if old_asset["size"] <= CDN_LIMIT and old_asset["url"] == "./"+oldpath:
            old_bytes = git("show",previous+":"+oldpath)
            if digest(old_bytes) == old_asset["sha256"]:
                (output/oldpath).parent.mkdir(exist_ok=True, parents=True)
                (output/oldpath).write_bytes(old_bytes)

    # Build an independent distribution tree. Only explicitly generated public files are added.
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE":str(Path(tmp)/"index"),
               "GIT_AUTHOR_NAME":"github-actions[bot]", "GIT_COMMITTER_NAME":"github-actions[bot]",
               "GIT_AUTHOR_EMAIL":"41898282+github-actions[bot]@users.noreply.github.com",
               "GIT_COMMITTER_EMAIL":"41898282+github-actions[bot]@users.noreply.github.com"}
        git("read-tree","--empty",env=env)
        for path in [output/"bastion.json", *sorted(output.glob("packages/*/*.dbxp"))]:
            data = path.read_bytes()
            if path.suffix == ".dbxp" and len(data)>CDN_LIMIT:
                continue
            if path.name=="bastion.json" and file["size"]>CDN_LIMIT:
                # Above the CDN file limit serve only the catalog there, with a Pages download.
                doc = json.loads(data)
                record = doc["plugins"][0]["versions"][0]["artifacts"][0]
                record["url"] = PAGES + record["url"][2:]
                data = (json.dumps(doc,ensure_ascii=False,indent=2)+"\n").encode()
            blob=git("hash-object","-w","--stdin",data=data).decode().strip()
            git("update-index","--add","--cacheinfo","100644",blob,path.relative_to(output).as_posix(),env=env)
        tree = git("write-tree",env=env).decode().strip()
        if not parents or tree != git("rev-parse", previous+"^{tree}").decode().strip():
            commit=git("commit-tree",tree,*parents,"-m","同步堡垒机签名包和加速目录 "+version,env=env).decode().strip()
            git("push","origin",commit+":"+DIST)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    publish(args.output)

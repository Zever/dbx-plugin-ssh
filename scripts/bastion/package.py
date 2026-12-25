"""Validate an unsigned Windows candidate before signing its exact checksums.json."""
import argparse
import hashlib
import json
import os
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = "https://github.com/Zever/dbx-plugin-ssh"
ID = "io.dbx.ssh"
EXE = "bin/windows-x64/dbx-plugin-ssh.exe"
STORE = "zever-bastion"
KEY = json.loads((Path(__file__).with_name("public-key.json")).read_bytes())


def digest(content):
    return hashlib.sha256(content).hexdigest()


def candidate(path, manifest):
    with zipfile.ZipFile(path) as package:
        names = package.namelist()
        if len(names) != len(set(names)) or sum(i.file_size for i in package.infolist()) > 512*1024*1024:
            raise ValueError("Invalid package layout")
        files = {}
        for n in names:
            if n not in {EXE, "manifest.json", "ui/index.html", "checksums.json"}:
                if not n.startswith("assets/") or ".." in n or "\\" in n or ":" in n:
                    raise ValueError("Unexpected package member")
            files[n] = package.read(n)
    actual = json.loads(files["manifest.json"])
    expected = dict(manifest)
    expected["entrypoints"]["backend"]["executable"] = EXE
    if actual != expected or actual["id"] != ID or actual["publisher"] != "Zever":
        raise ValueError("Manifest does not match the validated checkout")
    if not files[EXE].startswith(b"MZ") or b"sdk-root" in files[EXE] or not files["ui/index.html"]:
        raise ValueError("Missing UI, unexpected executable or unapproved SDK")
    checksums = json.loads(files["checksums.json"])
    if checksums != {"algorithm":"sha256","files":{n:digest(data) for n,data in files.items() if n!="checksums.json"}}:
        raise ValueError("Package checksum error")
    return files


def prepare(incoming, output, stable):
    manifest = json.loads((ROOT/"manifest.json").read_bytes())
    version = manifest["version"]
    filename = f"{ID}-{version}-windows-x64.dbxp"
    files = candidate(incoming/filename, manifest)
    # Load the signing helper from this workflow's trusted revision only.
    signature = subprocess.check_output(
        ["node", str(Path(__file__).with_name("sign.mjs"))], input=files["checksums.json"])
    if json.loads(signature)["key_id"] != KEY["keyId"]:
        raise ValueError("Signing key mismatch")
    files["signature.json"] = signature
    output.mkdir(parents=True,exist_ok=True)
    target = output / filename
    with zipfile.ZipFile(target,"w",zipfile.ZIP_DEFLATED,compresslevel=7) as package:
        for n,data in sorted(files.items()):
            info = zipfile.ZipInfo(n, date_time=(2026,1,1,0,0,0))
            info.create_system = 3
            info.external_attr = (0o100755 if n == EXE else 0o100644) << 16
            package.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    sha = digest(target.read_bytes())
    record = {
        "target": "windows-x64", "signingKeyId": KEY["keyId"], "size": target.stat().st_size,
        "url": f"{REPO}/releases/download/bastion-v{version}/{filename}", "sha256": sha,
    }
    catalog = build_catalog(manifest, stable, record)
    (output/"bastion.json").write_text(json.dumps(catalog,ensure_ascii=False,indent=2)+"\n", encoding="utf8")
    (output/"SHA256SUMS").write_text(f"{sha}  {filename}\n", encoding="ascii")
    print("Signed Windows x64 package:", filename, sha)


def build_catalog(manifest, stable, record):
    version = manifest["version"]
    # DBX's catalog matcher rejects beta builds against stable lower bounds.
    # Keep engines.dbx in the signed package for the beta-aware installer.
    return {
        "catalogVersion": 1,
        "repository": {"id":STORE,"name":"Zever · SSH 堡垒机","homepage":REPO},
        "compatibility": [{"pluginId":ID,"version":version,"hostApi":manifest["engines"]["host_api"]}],
        "plugins": [{
            "id":ID, "publisher":"Zever","verified":False,"source":REPO+"/tree/bastion",
            "homepage":REPO,"name":"SSH 堡垒机增强版","description":"终端与 SFTP 独立连接，保留普通 SSH 登录。",
            "tags":["ssh","sftp","bastion"],"permissions":manifest["permissions"],"mcpTools":True,
            "latestVersion":version,
            "versions":[{"version":version,"releaseNotes":f"基于官方 {stable}，仅适用于 Windows x64。","artifacts":[record]}],
        }],
    }


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("stable")
    args=parser.parse_args()
    prepare(args.input, args.output, args.stable)

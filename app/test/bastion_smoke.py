"""Loopback SSH gateway, one channel per connection. Needs asyncssh and a built sidecar."""
import asyncio
import base64
import os
from pathlib import Path
import secrets
import struct
import sys
from tempfile import TemporaryDirectory

import asyncssh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from sidecar_client import SidecarClient, SidecarError, lifecycle_params


async def exercise(work, binary):
    password = secrets.token_urlsafe()
    key = asyncssh.generate_private_key("ssh-ed25519")
    user = "operator_test"
    home = work / "files"
    home.mkdir()
    links, channels, typed = [], [], []
    reject_files = False
    interactive_login = False

    class Server(asyncssh.SSHServer):
        def connection_made(self, conn):
            links.append(conn)

        def password_auth_supported(self):
            return not interactive_login

        def kbdint_auth_supported(self):
            return interactive_login

        def get_kbdint_challenge(self, username, lang, submethods):
            return "", "", "en", [("Password: ", False)]

        def validate_kbdint_response(self, username, responses):
            return username == user and responses == [password]

        def validate_password(self, username, supplied):
            return username == user and supplied == password

    def channel(connection, kind):
        index = links.index(connection)
        duplicate = any(link == index for link, _ in channels)
        channels.append((index, kind))
        if duplicate:
            connection.close()
        return not duplicate

    async def shell(process):
        kind = "exec" if process.command else "shell"
        if not channel(process.channel.get_connection(), kind):
            return
        if kind == "exec":
            process.exit(1)
            return
        process.stdout.write("welcome to test gateway\r\n$ ")
        async for line in process.stdin:
            typed.append(line.strip())
            process.stdout.write("still-alive\r\n$ ")

    def sftp(chan):
        ok = channel(chan.get_connection(), "sftp")
        if not ok or reject_files:
            raise asyncssh.ChannelOpenError(asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED, "SFTP unavailable")
        return asyncssh.SFTPServer(chan, chroot=os.fsencode(home))

    listener = await asyncssh.create_server(
        Server, "127.0.0.1", 0, server_host_keys=[key], process_factory=shell, sftp_factory=sftp
    )
    profile = work / "profile"
    profile.mkdir()
    client = SidecarClient.start(binary=str(binary), data_dir=str(profile), timeout=8)
    challenges = []

    def challenge(event):
        if event.get("method") != "connection/challenge":
            return None
        data = event["params"].get("params", event["params"])
        assert data["fingerprint"].rstrip("=") == key.get_fingerprint().rstrip("=")
        challenges.append(data["challengeId"])
        return {"method": "ssh/host-key/resolve", "params": {
            "operationId": data["operationId"], "challengeId": data["challengeId"],
            "accept": True, "remember": True,
        }}

    async def call(method, **params):
        return await asyncio.to_thread(client.request, method, params, on_event=challenge)

    async def must_reject(method, **params):
        try:
            await call(method, **params)
        except SidecarError:
            return
        raise AssertionError(f"unexpected success for {method}")

    async def open_tab(name, **extra):
        return await call("ssh/session/open", connectionId="mock", workbenchId=name,
                          cols=100, rows=30, **extra)

    async def wait_text(sid, text):
        for _ in range(45):
            await call("ssh/sessions/list")
            out = b"".join(data[9:] for name, data in client.binary_frames
                           if name == "ssh/terminal/out/" + sid)
            if text in out:
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"terminal did not survive: {channels}")

    async def transfer(sid):
        # Exercise the binary upload and download paths used by drag and drop.
        path = "/dir/中文 file.txt"
        data = os.urandom(600_000)
        await call("local/preferences/set", transfer_compress_mode="on", transfer_compress_threshold_mib=0)
        upload = await call("sftp/upload/start", sessionId=sid, remotePath=path, size=len(data))
        tid = upload["taskId"]
        for offset in range(0, len(data), 128 * 1024):
            chunk = data[offset:offset + 128 * 1024]
            client.send_binary(f"sftp/upload/{tid}", struct.pack(">Q", offset) + chunk)
            for _ in range(50):
                await call("ssh/sessions/list")
                if any(e.get("method") == "sftp/upload/ack" and e["params"]["taskId"] == tid
                       and e["params"]["offset"] == offset for e in client.events):
                    break
                await asyncio.sleep(0.04)
            else:
                raise AssertionError("upload acknowledgment missing")
        await call("sftp/upload/finish", taskId=tid)
        for _ in range(100):
            await call("ssh/sessions/list")
            if any(e.get("method") == "sftp/transfer/progress" and e["params"]["taskId"] == tid
                   and e["params"]["status"] == "completed" for e in client.events):
                break
            await asyncio.sleep(0.04)
        assert (home / path[1:]).read_bytes() == data
        download = await call("sftp/download/start", sessionId=sid, remotePath=path)
        tid = download["taskId"]
        offset = 0
        while offset < len(data):
            part = await call("sftp/download/next", taskId=tid, offset=offset)
            assert part["length"] > 0
            offset += part["length"]
        await call("sftp/download/finish", taskId=tid)
        frames = [buf for ch, buf in client.binary_frames if ch == "sftp/download/" + tid]
        assert b"".join(buf[8:] for buf in frames) == data
        await call("sftp/delete", sessionId=sid, path=path)
        print("binary upload and download: 600000 bytes equal")

    try:
        await asyncio.to_thread(client.initialize)
        config = {"authentication": "password", "bastion_mode": True,
                  "bastion_sftp_directory": "/site files",
                  "startup_commands": "unwanted", "terminal_keepalive_secs": 0}
        payload = lifecycle_params({"id": "mock", "db_type": "ssh", "name": "loopback",
                                    "host": "127.0.0.1", "port": listener.get_port(),
                                    "username": user, "password": password, "external_config": config})
        for bad in [{"bastion_mode": "yes"}, {"bastion_sftp_directory": "relative"},
                    {"bastion_sftp_directory": "/bad\npath"}]:
            invalid = {**payload, "connection": {**payload["connection"], "external_config": {**config, **bad}}}
            await must_reject("connection/connect", **invalid)
        await call("connection/connect", **payload)
        # Subsequent opens have just a connectionId, never a password.
        opened = await open_tab("first")
        sid = opened["sessionId"]
        await asyncio.sleep(0.45)
        print("after terminal open", channels, flush=True)
        assert channels == [(0, "shell")] and not typed, "interactive shell must be the only channel"
        assert opened["bastionMode"] and not opened["directoryTrackingSupported"]
        await wait_text(sid, b"welcome")
        attached = await call("ssh/session/attach", connectionId="mock", workbenchId="first", afterSequence=0)
        assert attached["bastionMode"] and not attached["directoryTrackingSupported"]
        assert attached["bastionSftpDirectory"] == opened["bastionSftpDirectory"] == "/site files"
        assert password not in str(opened) + str(attached)
        await must_reject("ssh/exec", sessionId=sid, command="echo probe")
        await must_reject("ssh/metrics", sessionId=sid)
        await must_reject("sftp/diskUsage", sessionId=sid, path="/")
        assert channels == [(0, "shell")], channels
        assert (await call("sftp/home", sessionId=sid))["path"] == "/"
        await call("sftp/createDirectory", sessionId=sid, path="/dir")
        content = b"\0dbx-test\n"
        await call("sftp/write", sessionId=sid, remotePath="/dir/file", dataBase64=base64.b64encode(content).decode())
        entries = (await call("sftp/list", sessionId=sid, path="/dir", includeOwner=True))["entries"]
        assert any(entry["name"] == "file" for entry in entries)
        await call("sftp/rename", sessionId=sid, sourcePath="/dir/file", targetPath="/dir/after")
        read = await call("sftp/read", sessionId=sid, path="/dir/after", maxBytes=4096)
        assert base64.b64decode(read["dataBase64"]) == content
        await call("sftp/delete", sessionId=sid, path="/dir/after")
        assert not list((home / "dir").iterdir())
        await transfer(sid)
        assert channels == [(0, "shell"), (1, "sftp")], channels
        assert len(challenges) == 1
        await asyncio.to_thread(client.send_binary, "ssh/terminal/in/" + sid, struct.pack(">Q", 1) + b"hi\r")
        await wait_text(sid, b"still-alive")
        await call("ssh/session/close", sessionId=sid)
        await asyncio.wait_for(links[1].wait_closed(), 5)
        print("dedicated SFTP CRUD + interactive PTY + transport cleanup OK")

        reject_files = True
        second = await open_tab("reopen")
        sid = second["sessionId"]
        await wait_text(sid, b"welcome")
        await must_reject("sftp/home", sessionId=sid)
        await asyncio.to_thread(client.send_binary, "ssh/terminal/in/" + sid, struct.pack(">Q", 1) + b"test\r")
        await wait_text(sid, b"still-alive")
        assert channels[-2:] == [(2, "shell"), (3, "sftp")], channels
        assert typed == ["hi", "test"], typed
        await call("ssh/session/close", sessionId=sid)
        assert len(challenges) == 1
        print("saved login + SFTP denial leaves terminal usable OK")

        reject_files = False
        interactive_login = True
        third = await open_tab("keyboard")
        sid = third["sessionId"]
        await wait_text(sid, b"welcome")
        assert (await call("sftp/home", sessionId=sid))["path"] == "/"
        assert channels[-2:] == [(4, "shell"), (5, "sftp")]
        await call("ssh/session/close", sessionId=sid)
        await asyncio.wait_for(links[5].wait_closed(), 5)
        print("password through keyboard-interactive OK")

        interactive_login = False
        config["read_only"] = True
        await call("connection/connect", **payload)
        sid = (await open_tab("readonly"))["sessionId"]
        await wait_text(sid, b"welcome")
        await call("sftp/list", sessionId=sid, path="/")
        await must_reject("sftp/createDirectory", sessionId=sid, path="/denied")
        assert not (home / "denied").exists()
        await call("ssh/session/close", sessionId=sid)
        print("read-only file guard OK")

        config["read_only"] = False
        await call("connection/connect", **payload)
        sid = (await open_tab("changed"))["sessionId"]
        await wait_text(sid, b"welcome")
        before_change = len(links)
        changed = {**payload, "connection": {**payload["connection"], "username": "other"}}
        await call("connection/connect", **changed)
        await must_reject("sftp/home", sessionId=sid)
        assert len(links) == before_change
        await call("ssh/session/close", sessionId=sid)
        print("edited profile cannot redirect an existing tab OK")
        assert not any(password.encode() in f.read_bytes() for f in profile.rglob("*") if f.is_file())
    finally:
        await asyncio.to_thread(client.close)
        listener.close()
        await listener.wait_closed()
        for link in links:
            link.close()


if __name__ == "__main__":
    with TemporaryDirectory(dir=Path(__file__).parent) as tmp:
        asyncio.run(asyncio.wait_for(exercise(Path(tmp), Path(os.environ["DBX_PLUGIN_SIDECAR"])), 55))

"""Verify the actual release, including failure cases. No private key required."""
import copy
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/bastion"))
pkg = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else None


class Publish(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads((ROOT / "catalog/bastion.json").read_bytes())
        self.plugin = self.catalog["plugins"][0]
        self.version = self.plugin["latestVersion"]

    def test_catalog_checks_host_api_but_package_checks_dbx(self):
        import package
        with zipfile.ZipFile(pkg) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        self.assertTrue(manifest["engines"]["dbx"])
        self.assertEqual(self.catalog["compatibility"], [{
            "pluginId": manifest["id"], "version": manifest["version"],
            "hostApi": manifest["engines"]["host_api"],
        }])
        stable = json.loads((ROOT / "scripts/bastion/upstream.json").read_bytes())["tag"]
        artifact = self.plugin["versions"][0]["artifacts"][0]
        self.assertEqual(package.build_catalog(manifest, stable, artifact), self.catalog)

    def test_supports_two_distinct_urls(self):
        self.assertTrue((ROOT / "scripts/bastion/mirror.py").exists(), "missing mirror builder")
        import mirror
        self.assertIsNotNone(pkg)
        payload = pkg.read_bytes()
        original = copy.deepcopy(self.catalog)
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            output = Path(tmp)
            mirror.render(self.catalog, payload, output)
            self.assertEqual(self.catalog, original)
            rel = json.loads((output/"bastion.json").read_bytes())["plugins"][0]["versions"][0]["artifacts"][0]
            self.assertEqual(rel["sha256"], original["plugins"][0]["versions"][0]["artifacts"][0]["sha256"])
            self.assertFalse(rel["url"].startswith(("/", "http")))
            for base in ["https://zever.github.io/dbx-plugin-ssh/", "https://fastly.jsdelivr.net/gh/Zever/dbx-plugin-ssh@bastion-dist/"]:
                package = urljoin(base+"bastion.json",rel["url"])
                self.assertTrue(package.startswith(base+"packages/"+self.version+"/"))
                self.assertEqual((output/rel["url"]).read_bytes(), payload)

    def test_rejects_tampering(self):
        import mirror
        payload = pkg.read_bytes()
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            output = Path(tmp)
            with self.assertRaises(ValueError):
                mirror.render(self.catalog, payload[:-1]+bytes([payload[-1]^1]), output)
            for bad in ("", "0.7.23-beta.1", "../invalid"):
                self.plugin["latestVersion"] = bad
                with self.assertRaises(ValueError):
                    mirror.render(self.catalog,payload,output)
            self.plugin["latestVersion"] = self.version
            self.plugin["versions"][0]["artifacts"][0]["url"] = "https://example.invalid/test"
            with self.assertRaises(ValueError):
                mirror.render(self.catalog,payload,output)
            self.assertEqual(list(output.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

"""Linux tests for the full-site npm lifecycle. All fixtures use temporary sites."""
import base64
import fcntl
import functools
import hashlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch


script = Path(__file__).resolve().parents[1] / "scripts/origin-client-build.py"
spec = importlib.util.spec_from_file_location("origin_client_build", script)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root, self.scratch = base / "site", base / "scratch"
        self.client = self.root / "client"
        self.scratch.mkdir()
        for name in ("src", "public", "scripts", "build", "node_modules/manual"):
            (self.client / name).mkdir(parents=True)
        self.manual = self.client / "node_modules/manual/keep"
        self.manual.write_bytes(b"preserve")
        self.manual_ino = self.manual.stat().st_ino
        (self.client / "build/index.html").write_text("previous")
        (self.client / "src/content.txt").write_text("new page")
        self.package = {"name": "test-client", "version": "1.0.0",
                        "scripts": {"build": "node scripts/build.js"}}
        (self.client / "package.json").write_text(json.dumps(self.package))
        (self.client / "package-lock.json").write_text(json.dumps({"packages": {"": {}}}))

    def tearDown(self):
        self.assertEqual(self.manual.read_bytes(), b"preserve")
        self.assertEqual(self.manual.stat().st_ino, self.manual_ino)

    def build(self, *args, **kwargs):
        return hook.build_client(self.root, self.scratch, *args, **kwargs)

    def fake_npm(self, command, *, cwd, check, pass_fds):
        self.assertTrue(check)
        self.assertEqual(len(pass_fds), 1)
        self.assertEqual(cwd.parent, self.scratch)
        if command[:2] == ["npm", "ci"]:
            (cwd / "node_modules").mkdir()
        else:
            self.assertEqual(command, ["npm", "run", "build"])
            for name, text in (("index.html", "new page"), ("static/js/main.js", "app"),
                               ("sitemap.xml", "<urlset/>"),
                               ("asset-manifest.json", '{"entrypoints":["static/js/main.js"]}')):
                f = cwd / "build" / name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)

    def test_private_build_with_manual_modules_present(self):
        self.build(self.fake_npm, consumers=lambda work: None)
        self.assertEqual((self.client / "build/index.html").read_text(), "new page")
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_other_checkouts_keep_original_npm_commands(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        shutil.copy2(script.with_name("install-client.js"), scripts)
        fake_bin = self.scratch / "bin"
        fake_bin.mkdir()
        npm = fake_bin / "npm"
        npm.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CAPTURE"\n')
        npm.chmod(0o755)
        capture = self.scratch / "calls"
        subprocess.run(["node", str(scripts / "install-client.js")], cwd=self.root, check=True,
                       env=dict(os.environ, PATH=str(fake_bin) + ":" + os.environ["PATH"],
                                CAPTURE=str(capture)))
        self.assertEqual(capture.read_text().splitlines(),
                         ["install --prefix client", "run build --prefix client"])

    def test_running_process_blocks_private_cleanup(self):
        def busy(command, **opts):
            self.fake_npm(command, **opts)
            if command[1] == "run":
                child = subprocess.Popen(["sleep", "60"], cwd=opts["cwd"])
                self.addCleanup(child.wait)
                self.addCleanup(child.terminate)
        with self.assertRaisesRegex(RuntimeError, "Another process"):
            self.build(busy)
        work, = self.scratch.iterdir()
        self.assertTrue((work / "node_modules").is_dir())

    def test_failed_build_blocks_retry_without_another_install(self):
        def fail(command, **opts):
            if command[1] == "run":
                raise subprocess.CalledProcessError(2, command)
            self.fake_npm(command, **opts)
        with self.assertRaises(subprocess.CalledProcessError):
            self.build(fail)
        work, = self.scratch.iterdir()
        self.assertTrue((work / "node_modules").is_dir())
        original_inode = work.stat().st_ino
        with self.assertRaisesRegex(RuntimeError, "Existing build workspace"):
            self.build(lambda *args, **opts: self.fail("Previous failed build was retried"))
        self.assertEqual([w.stat().st_ino for w in self.scratch.iterdir()], [original_inode])

    def test_invalid_output_preserves_private_install(self):
        def invalid(command, **opts):
            self.fake_npm(command, **opts)
            if command[1] == "run":
                (opts["cwd"] / "build/static/js/main.js").unlink()
        with self.assertRaises(RuntimeError):
            self.build(invalid)
        self.assertEqual(sum((w / "node_modules").is_dir() for w in self.scratch.iterdir()), 1)

    def test_concurrent_build_and_source_symlink_refused(self):
        fd = os.open(self.client, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.build(self.fake_npm)
        finally:
            os.close(fd)
        (self.client / "src/alias").symlink_to(self.manual)
        with self.assertRaisesRegex(RuntimeError, "input type"):
            self.build(self.fake_npm)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_swapped_build_link_never_removed(self):
        def swap(command, **opts):
            self.fake_npm(command, **opts)
            if command[1] == "run":
                link = opts["cwd"] / "build"
                link.rename(opts["cwd"] / "old-link")
                link.symlink_to(self.root)
        with self.assertRaisesRegex(RuntimeError, "Build link changed"):
            self.build(swap)
        work, = self.scratch.iterdir()
        self.assertTrue((work / "node_modules").is_dir())

    def test_real_npm_install_and_build_using_only_local_registry(self):
        registry = Path(self.temp.name) / "registry"
        registry.mkdir()
        tar = registry / "fixture.tgz"
        with tarfile.open(tar, "w:gz") as archive:
            for name, contents in {
                "package/package.json": b'{"name":"fixture","version":"1.0.0","main":"index.js"}',
                "package/index.js": b'module.exports="from private install"',
            }.items():
                info = tarfile.TarInfo(name)
                info.size = len(contents)
                archive.addfile(info, io.BytesIO(contents))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                functools.partial(QuietHandler, directory=str(registry)))
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/fixture.tgz"
        self.package["dependencies"] = {"fixture": url}
        (self.client / "package.json").write_text(json.dumps(self.package))
        lock = dict(name="test-client", version="1.0.0", lockfileVersion=3, requires=True,
                    packages={"": self.package, "node_modules/fixture": {
                        "version": "1.0.0", "resolved": url,
                        "integrity": "sha512-" + base64.b64encode(
                            hashlib.sha512(tar.read_bytes()).digest()).decode()}})
        (self.client / "package-lock.json").write_text(json.dumps(lock))
        (self.client / "scripts/build.js").write_text('''
const fs = require("node:fs");
const text = require("fixture");
fs.mkdirSync("build/static/js", { recursive: true });
fs.writeFileSync("public/sitemap.xml", "<urlset/>");
fs.copyFileSync("public/sitemap.xml", "build/sitemap.xml");
fs.writeFileSync("build/index.html", text);
fs.writeFileSync("build/static/js/main.js", text);
fs.writeFileSync("build/asset-manifest.json", JSON.stringify({entrypoints: ["static/js/main.js"]}));
''')
        with patch.dict(os.environ, {"npm_config_registry": url.rsplit("/", 1)[0],
                                     "npm_config_audit": "false", "npm_config_fund": "false",
                                     "npm_config_cache": str(registry / "cache")}):
            self.build()
        self.assertEqual((self.client / "build/index.html").read_text(), "from private install")
        self.assertEqual((self.client / "public/sitemap.xml").read_text(), "<urlset/>")
        self.assertEqual(list(self.scratch.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

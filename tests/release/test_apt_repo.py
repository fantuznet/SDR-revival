"""The signed apt repository: built from small packages with a throwaway key, read by apt itself."""

import contextlib
import functools
import http.server
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("apt_repo", ROOT / "scripts/ci/apt_repo.py")
apt_repo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(apt_repo)
TOOLS = ("gpg", "gpgconf", "dpkg-deb", "apt-get", "apt-cache")
WORKFLOWS = ROOT / ".github/workflows"


def release(tag, *, draft=False, prerelease=False):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease}


class Choice(unittest.TestCase):
    def test_newest_published_releases_by_version(self):
        listed = [
            release("v0.9.1"),
            release("v0.31.0", draft=True),
            release("v0.10.0"),
            release("v0.32.0-rc.1", prerelease=True),
            release("nightly"),
            release("v0.30.0"),
        ]
        chosen = [r["tag_name"] for r in apt_repo.choose(listed, 2)]
        self.assertEqual(chosen, ["v0.30.0", "v0.10.0"])


class Published(unittest.TestCase):
    def test_boxes_look_where_the_website_puts_it(self):
        fields = dict(
            line.split(": ", 1)
            for line in apt_repo.SOURCES.read_text(encoding="utf-8").splitlines()
            if not line.startswith("#")
        )
        self.assertEqual(fields["URIs"], "https://fantuznet.github.io/SDR-revival/apt")
        self.assertEqual(fields["Suites"], apt_repo.SUITE)
        self.assertEqual(fields["Components"], apt_repo.COMPONENT)
        self.assertEqual(fields["Signed-By"], f"/usr/share/keyrings/{apt_repo.KEYRING}")

    @unittest.skipUnless(shutil.which("gpg"), "needs gpg")
    def test_the_guide_shows_the_fingerprint_of_the_key_in_the_packages(self):
        key = ROOT / "packaging/apt" / apt_repo.KEYRING
        self.assertNotIn("PRIVATE KEY", key.read_text(encoding="utf-8"))
        shown = apt_repo.run("gpg", "--batch", "--with-colons", "--show-keys", str(key))
        guide = (ROOT / "docs/apt-repository.md").read_text(encoding="utf-8").replace(" ", "")
        for fingerprint in apt_repo.fingerprints(shown):
            self.assertTrue(fingerprint in guide, f"docs/apt-repository.md lacks {fingerprint}")

    def test_only_the_signing_job_sees_the_key_and_it_runs_no_other_code(self):
        for path in WORKFLOWS.glob("*.yml"):
            if path.name != "pages.yml":
                self.assertNotIn("APT_SIGNING_KEY", path.read_text(encoding="utf-8"), path.name)
        jobs = re.split(
            r"\n  (?=[a-z-]+:\n)", (WORKFLOWS / "pages.yml").read_text(encoding="utf-8")
        )
        holders = [job for job in jobs if "secrets.APT_SIGNING_KEY" in job]
        self.assertEqual(len(holders), 1)
        self.assertIn("environment: apt-signing", holders[0])
        self.assertIn("if: github.ref == 'refs/heads/main'", holders[0])
        self.assertNotRegex(holders[0], r"\b(pip|npm|curl|apt-get)\b")
        for used in re.findall(r"uses: (\S+)", holders[0]):
            self.assertTrue(used.startswith("actions/"), used)


@unittest.skipUnless(sys.platform.startswith("linux"), "Debian packages")
@unittest.skipUnless(all(map(shutil.which, TOOLS)), f"needs {', '.join(TOOLS)}")
class Repository(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.private, cls.public = cls.make_key("one")
        cls.other_private, cls.other_public = cls.make_key("two")

    @classmethod
    def make_key(cls, name):
        """The commands of docs/apt-repository.md."""
        home = cls.work / f"gpg-{name}"
        home.mkdir(mode=0o700)
        gpg = ("gpg", "--homedir", str(home), "--batch", "--quiet")
        subprocess.run(
            [
                *gpg,
                "--passphrase",
                "",
                "--quick-gen-key",
                f"Test {name}",
                "ed25519",
                "sign",
                "never",
            ],
            check=True,
            capture_output=True,
        )
        export = functools.partial(subprocess.run, check=True, capture_output=True, text=True)
        private = export([*gpg, "--armor", "--export-secret-keys"]).stdout
        public = cls.work / f"{name}.asc"
        public.write_text(export([*gpg, "--armor", "--export"]).stdout, encoding="utf-8")
        subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"], check=False)
        return private, public

    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.debs = self.dir / "debs"
        self.site = self.dir / "site"
        self.site.mkdir()

    def add_release(self, version):
        folder = self.debs / f"v{version}"
        folder.mkdir(parents=True)
        for name, arch in (("sdr-box", "all"), ("sdrbox", "all"), ("sdrdsp-vulkan", "arm64")):
            tree = self.dir / "tree"
            (tree / "DEBIAN").mkdir(parents=True)
            (tree / "DEBIAN/control").write_text(
                f"Package: {name}\nVersion: {version}\nArchitecture: {arch}\n"
                "Maintainer: Test <test@example.org>\nInstalled-Size: 1\n"
                "Description: test\n With a second line.\n .\n And a third.\n",
                encoding="utf-8",
            )
            deb = folder / f"{name}_{version}_{arch}.deb"
            subprocess.run(["dpkg-deb", "--build", tree, deb], check=True, capture_output=True)
            shutil.rmtree(tree)

    def build(self, *, key=None, keep=5, out="apt"):
        with contextlib.redirect_stdout(io.StringIO()):
            apt_repo.build(self.debs, self.public, self.site / out, keep, key or self.private)
        return self.site / out

    def serve(self):
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        handler = functools.partial(Quiet, directory=self.site)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def apt(self, command, *args, address="", key=None, arch="amd64"):
        """apt with its own folders: no root, and nothing of this computer changes."""
        root = self.dir / "root"
        for folder in ("etc/apt/sources.list.d", "state/lists/partial", "cache/archives/partial"):
            (root / folder).mkdir(parents=True, exist_ok=True)
        (root / "status").touch()
        if address:
            text = apt_repo.SOURCES.read_text(encoding="utf-8")
            text = re.sub(r"(?m)^URIs: .*", f"URIs: {address}/apt", text)
            text = re.sub(r"(?m)^Signed-By: .*", f"Signed-By: {key or self.public}", text)
            (root / "etc/apt/sources.list.d/sdr-box.sources").write_text(text, encoding="utf-8")
        options = {
            "Dir::Etc": root / "etc/apt",
            "Dir::State": root / "state",
            "Dir::State::status": root / "status",
            "Dir::Cache": root / "cache",
            "APT::Architecture": arch,
            "APT::Architectures": arch,
            "APT::Sandbox::User": "",
            "Acquire::Languages": "none",
        }
        settings = [part for k, v in options.items() for part in ("-o", f"{k}={v}")]
        return subprocess.run(
            [command, *settings, *args],
            capture_output=True,
            text=True,
            cwd=self.dir,
            env={**os.environ, "LC_ALL": "C", "no_proxy": "127.0.0.1"},
        )

    def update(self, **options):
        done = self.apt("apt-get", "update", "--error-on=any", **options)
        return done.returncode, done.stdout + done.stderr

    def versions(self, package, **options):
        listed = self.apt("apt-cache", "madison", package, **options).stdout
        return [line.split("|")[1].strip() for line in listed.splitlines()]

    def test_apt_reads_it_and_downloads_from_it(self):
        for version in ("0.9.0", "0.10.0"):
            self.add_release(version)
        self.build()
        code, said = self.update(address=self.serve())
        self.assertEqual(code, 0, said)
        self.assertEqual(self.versions("sdrbox"), ["0.10.0", "0.9.0"])
        self.assertEqual(self.versions("sdrdsp-vulkan"), [])  # not for this architecture
        got = self.apt("apt-get", "download", "sdrbox")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertTrue((self.dir / "sdrbox_0.10.0_all.deb").is_file())

    def test_an_arm64_box_gets_its_own_package_too(self):
        self.add_release("0.10.0")
        self.build()
        code, said = self.update(address=self.serve(), arch="arm64")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.versions("sdrdsp-vulkan", arch="arm64"), ["0.10.0"])

    def test_apt_refuses_another_key(self):
        self.add_release("0.10.0")
        self.build()
        code, said = self.update(address=self.serve(), key=self.other_public)
        self.assertNotEqual(code, 0, said)
        self.assertEqual(self.versions("sdrbox"), [])

    def test_apt_refuses_changed_files(self):
        self.add_release("0.10.0")
        apt = self.build()
        address = self.serve()
        for deb in apt.glob("pool/0.10.0/sdrbox_*"):
            deb.write_bytes(deb.read_bytes()[:-1] + b"!")
        self.assertEqual(self.update(address=address)[0], 0)
        self.assertNotEqual(self.apt("apt-get", "download", "sdrbox").returncode, 0)
        signed = apt / "dists/stable/InRelease"
        signed.write_text(signed.read_text().replace("Origin: SDR box", "Origin: SDR fox"))
        shutil.rmtree(self.dir / "root")
        self.assertNotEqual(self.update(address=address)[0], 0)

    def test_an_old_signed_list_from_a_web_cache_still_works(self):
        for version in ("0.8.0", "0.9.0", "0.10.0"):
            self.add_release(version)
        before = self.build(keep=2, out="before")
        self.add_release("0.11.0")
        after = self.build(keep=2)
        for name in ("InRelease", "Release", "Release.gpg"):
            shutil.copy(before / "dists/stable" / name, after / "dists/stable" / name)
        code, said = self.update(address=self.serve())
        self.assertEqual(code, 0, said)
        self.assertEqual(self.versions("sdrbox"), ["0.10.0", "0.9.0"])

    def test_only_the_newest_releases_are_on_offer(self):
        for version in ("0.8.0", "0.9.0", "0.10.0"):
            self.add_release(version)
        apt = self.build(keep=2)
        self.assertEqual({p.name for p in (apt / "pool").iterdir()}, {"0.9.0", "0.10.0"})

    def test_a_key_that_boxes_do_not_trust_signs_nothing(self):
        self.add_release("0.10.0")
        with self.assertRaisesRegex(SystemExit, "is not the one in one.asc"):
            self.build(key=self.other_private)
        self.assertFalse((self.site / "apt/dists/stable/InRelease").exists())

    def test_the_private_key_stays_out_of_the_repository(self):
        self.add_release("0.10.0")
        for path in self.build().rglob("*"):
            if path.is_file():
                self.assertNotIn(b"PRIVATE KEY", path.read_bytes(), path)


if __name__ == "__main__":
    unittest.main()

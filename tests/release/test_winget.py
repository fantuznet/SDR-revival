"""The winget manifests of a release, against winget's own schemas (#353)."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "packaging" / "windows" / "winget.py"
SCHEMAS = Path(__file__).with_name("winget-schema")
SETUP = (ROOT / "packaging" / "windows" / "setup.iss").read_text(encoding="utf-8-sig")

spec = importlib.util.spec_from_file_location("winget_manifests", SCRIPT)
winget = importlib.util.module_from_spec(spec)
spec.loader.exec_module(winget)

DOWNLOADS = "https://github.com/example/sdr/releases/download"
ADDRESS = f"{DOWNLOADS}/v1.20.3/sdrbox-windows-x64-1.20.3-setup.exe"
DIGEST = hashlib.sha256(b"setup program").hexdigest()
TYPES = {"string": str, "array": list, "object": dict, "null": type(None)}


def problems(value, rule, root, where="manifest"):
    """What breaks the JSON schema `rule`. A keyword it does not know is an
    error, so a newer schema cannot pass because half of it was ignored."""
    rule = dict(rule)
    if "$ref" in rule:
        name = rule.pop("$ref").removeprefix("#/definitions/")
        yield from problems(value, root["definitions"][name], root, where)
    for word, want in rule.items():
        if word in ("$id", "$schema", "description", "title", "definitions", "default"):
            continue
        if word == "type":
            types = want if isinstance(want, list) else [want]
            if not any(isinstance(value, TYPES[t]) for t in types if t in TYPES):
                yield f"{where}: not a {want}"
        elif word in ("enum", "const"):
            if value not in (want if word == "enum" else [want]):
                yield f"{where}: {value!r} is not one of {want}"
        elif word == "pattern":
            if isinstance(value, str) and not re.search(want, value):
                yield f"{where}: {value!r} does not match {want}"
        elif word == "format":
            if want != "date" or not re.fullmatch(r"\d{4}-\d\d-\d\d", value or ""):
                yield f"{where}: {value!r} is not a {want}"
        elif word in ("minLength", "maxLength", "minItems", "maxItems"):
            sized = str if word.endswith("Length") else list
            if isinstance(value, sized):
                ok = len(value) >= want if word.startswith("min") else len(value) <= want
                if not ok:
                    yield f"{where}: {word} {want}, has {len(value)}"
        elif word == "uniqueItems":
            if isinstance(value, list) and len({json.dumps(v) for v in value}) != len(value):
                yield f"{where}: an item twice"
        elif word == "items":
            for i, item in enumerate(value if isinstance(value, list) else []):
                yield from problems(item, want, root, f"{where}[{i}]")
        elif word == "properties":
            # winget warns about a field it does not know: a typing error here.
            for key, item in (value if isinstance(value, dict) else {}).items():
                if key in want:
                    yield from problems(item, want[key], root, f"{where}.{key}")
                else:
                    yield f"{where}: no field {key}"
        elif word == "required":
            yield from (f"{where}: {key} is missing" for key in want if key not in value)
        else:
            yield f"{where}: the test does not know the keyword {word}"


def schema(content):
    name = f"manifest.{content['ManifestType']}.{content['ManifestVersion']}.json"
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8-sig"))


class Manifests(unittest.TestCase):
    def setUp(self):
        self.files = winget.manifests(ADDRESS, DIGEST, "2026-01-31", SETUP)

    def test_three_files_follow_wingets_schema(self):
        kinds = {c["ManifestType"] for c in self.files.values()}
        self.assertEqual(kinds, {"version", "installer", "defaultLocale"})
        for name, content in self.files.items():
            rules = schema(content)
            self.assertEqual(list(problems(content, rules, rules)), [], name)

    def test_the_schema_check_finds_mistakes(self):
        name = next(n for n in self.files if ".installer." in n)
        rules = schema(self.files[name])
        for change, needle in (
            ({"InstallerType": "setup"}, "InstallerType"),
            ({"Scop": "user"}, "no field Scop"),
            ({"Installers": []}, "minItems"),
            ({"Installers": [{"Architecture": "x64"}]}, "InstallerUrl is missing"),
            ({"PackageVersion": "1/2"}, "PackageVersion"),
            ({"MinimumOSVersion": "ten"}, "MinimumOSVersion"),
            ({"ReleaseDate": "31.1.2026"}, "ReleaseDate"),
        ):
            found = "\n".join(problems({**self.files[name], **change}, rules, rules))
            self.assertIn(needle, found)

    def test_installer_facts_come_from_the_setup_script(self):
        installer = self.files[f"{winget.IDENTIFIER}.installer.yaml"]
        self.assertEqual(installer["ProductCode"], "{0AA13F0F-DEA2-403C-AFA8-7C88C9A06091}_is1")
        self.assertEqual(installer["MinimumOSVersion"], "10.0.17763.0")
        self.assertEqual((installer["InstallerType"], installer["Scope"]), ("inno", "user"))
        self.assertIn("\nPrivilegesRequired=lowest\n", SETUP.replace("\r\n", "\n"))
        self.assertEqual(
            installer["Installers"],
            [
                {
                    "Architecture": "x64",
                    "InstallerUrl": ADDRESS,
                    "InstallerSha256": DIGEST.upper(),
                }
            ],
        )
        locale = self.files[f"{winget.IDENTIFIER}.locale.en-US.yaml"]
        # What Windows lists under Apps, by which winget finds the installed one.
        self.assertIn(f"\nAppPublisher={locale['Publisher']}\n", SETUP.replace("\r\n", "\n"))
        self.assertEqual(locale["PackageName"], "SDR box")
        self.assertTrue(locale["ReleaseNotesUrl"].endswith("/releases/tag/v1.20.3"))
        with self.assertRaisesRegex(winget.ManifestError, "AppId"):
            winget.setup_facts(SETUP.replace("AppId=", "AppIdent="))

    def test_yaml_reads_back_as_the_same_text(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        for name, content in self.files.items():
            text = winget.to_yaml(content)
            self.assertEqual(yaml.safe_load(text), content, name)  # versions and dates stay text
        for word in ("no", "1.10", "a: b", "a #b", '"x"', "- x", "~", "", "null", "Tür"):
            self.assertEqual(yaml.safe_load(f"k: {winget.scalar(word)}"), {"k": word})


class Inputs(unittest.TestCase):
    def test_only_a_final_setup_program_of_a_github_release(self):
        for address in (
            ADDRESS.replace("https:", "http:"),
            ADDRESS.replace("github.com", "github.com.example.org"),
            ADDRESS.replace("v1.20.3", "v1.20.4"),  # the tag and the file name differ
            ADDRESS.replace("1.20.3", "1.20.3-rc.1"),
            ADDRESS.replace("-setup.exe", ".zip"),
            ADDRESS.replace("1.20.3", "1.20.333333"),
            ADDRESS.replace("example/sdr", "../../sdr"),
            ADDRESS + "\nScope: machine",
            ADDRESS + "?x=1",
            f"https://github.com/example/{'a' * 5000}",
        ):
            with self.subTest(address[:120]), self.assertRaises(winget.ManifestError):
                winget.manifests(address, DIGEST, None, SETUP)

    def test_checksum_and_date(self):
        for digest in ("", DIGEST[:-1], DIGEST + "0", "g" * 64, DIGEST + "\n", f"sha256:{DIGEST}"):
            with self.subTest(digest), self.assertRaisesRegex(winget.ManifestError, "SHA-256"):
                winget.manifests(ADDRESS, digest, None, SETUP)
        for date in ("31.1.2026", "2026-02-30", "", "2026-01-31\nx"):
            with self.subTest(date), self.assertRaisesRegex(winget.ManifestError, "date"):
                winget.manifests(ADDRESS, DIGEST, date, SETUP)
        without = winget.manifests(ADDRESS, DIGEST, None, SETUP)
        self.assertNotIn("ReleaseDate", without[f"{winget.IDENTIFIER}.installer.yaml"])

    def test_the_command_writes_where_winget_pkgs_wants_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(winget.main([ADDRESS, DIGEST, "--out", tmp]), 0)
            publisher, package = winget.IDENTIFIER.split(".")
            folder = Path(tmp, "manifests", publisher[0].lower(), publisher, package, "1.20.3")
            self.assertEqual(out.getvalue().strip(), folder.as_posix())
            self.assertEqual(len(list(folder.iterdir())), 3)
            self.assertNotIn(b"\r", b"".join(p.read_bytes() for p in folder.iterdir()))
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                self.assertEqual(winget.main([ADDRESS, "abc", "--out", tmp + "/no"]), 2)
            self.assertIn("64 hexadecimal digits", errors.getvalue())
            self.assertFalse(Path(tmp, "no").exists())


class ReleaseStep(unittest.TestCase):
    """The job of release.yml, with a made-up answer of the GitHub API."""

    def setUp(self):
        text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.job = text.split("\n  winget:\n", 1)[1]

    def test_it_only_reads_and_comes_after_publication(self):
        self.assertIn("needs: publish", self.job)
        self.assertNotIn("write", self.job.split("steps:", 1)[0])
        self.assertNotIn("release upload", self.job)
        self.assertIn("!contains(github.ref_name, '-')", self.job)  # no pre-releases

    @unittest.skipIf(os.name == "nt", "a step of a Linux job")
    @unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs bash and jq")
    def test_it_prepares_the_published_file(self):
        script = textwrap.dedent(self.job.split("        run: |\n", 1)[1].split("\n      - ", 1)[0])
        name = "sdrbox-windows-x64-1.20.3-setup.exe"
        release = {
            "published_at": "2026-01-31T23:59:00Z",
            "assets": [
                {"name": name + ".sha256", "browser_download_url": "x", "digest": "sha256:00"},
                {"name": name, "browser_download_url": ADDRESS, "digest": f"sha256:{DIGEST}"},
            ],
        }
        for assets, code in ((release["assets"], 0), (release["assets"][:1], 1)):
            with self.subTest(code), tempfile.TemporaryDirectory() as tmp:
                answer = Path(tmp, "answer.json")
                answer.write_text(json.dumps({**release, "assets": assets}), encoding="utf-8")
                gh = Path(tmp, "gh")
                gh.write_text(f'#!/bin/sh\ncat "{answer}"\n', encoding="utf-8")
                gh.chmod(0o755)
                env = {
                    "PATH": f"{tmp}:/usr/local/bin:/usr/bin:/bin",
                    "RUNNER_TEMP": tmp,
                    "GH_REPO": "example/sdr",
                    "RELEASE_TAG": "v1.20.3",
                    "GITHUB_STEP_SUMMARY": f"{tmp}/summary",
                }
                p = subprocess.run(
                    ["bash", "-e", "-c", script], cwd=ROOT, env=env, capture_output=True, text=True
                )
                self.assertEqual(p.returncode != 0, bool(code), p.stderr)
                if code == 0:
                    summary = Path(tmp, "summary").read_text(encoding="utf-8")
                    for needle in (DIGEST.upper(), ADDRESS, "2026-01-31", "ManifestType: version"):
                        self.assertIn(needle, summary)
                    self.assertEqual(len(list(Path(tmp, "winget").rglob("*.yaml"))), 3)


if __name__ == "__main__":
    unittest.main()

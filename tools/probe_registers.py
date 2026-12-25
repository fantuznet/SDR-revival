"""Temporary: what the French and British files hold (removed before review)."""

import collections
import io
import json
import re
import tempfile
import urllib.error
import urllib.request
import zipfile

UA = "sdr-box/1 (+https://github.com/fantuznet/SDR-revival)"
BASE = "https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/tv-transmitter-guidance/tech-parameters/"
PAGE = "https://www.ofcom.org.uk/tv-radio-and-on-demand/coverage-and-transmitters/radio-tech-parameters"


def get(url, **headers):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, **headers}), timeout=60)


for url in (BASE + "txparamsvhf.csv", BASE + "txparamsvhf.csv?v=427889", BASE + "txparamsdab.csv?v=427887", PAGE,
            "https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/tv-transmitter-guidance/700-plan-clearance.xlsx"):
    for extra in ({}, {"Accept": "text/csv,text/html,*/*", "Accept-Language": "en"}):
        try:
            with get(url, **extra) as r:
                data = r.read()
                print("OK", url[-40:], extra, r.status, r.headers.get("Content-Type"), len(data))
                lines = data.splitlines()
                if url.endswith("xlsx"):
                    z = zipfile.ZipFile(io.BytesIO(data))
                    print(z.namelist())
                    print(z.read("xl/workbook.xml")[:1500])
                elif "csv" in url:
                    for line in lines[:4]:
                        print("   ", line[:400], b"...", line[-60:])
                    print("   non-ascii", [x[:80] for x in lines if any(c > 127 for c in x)][:3])
                else:
                    print(re.findall(rb"[^\"']+txparams[^\"']+", data)[:8])
                break
        except urllib.error.HTTPError as exc:
            print("HTTP", exc.code, url[-40:], extra, dict(exc.headers).get("Server"), exc.read(200))

index = json.load(get("https://www.data.gouv.fr/api/1/datasets/551d4ff3c751df55da0cd89f/"))
url = max(r["url"] for r in index["resources"] if r["url"].endswith("-export-etalab-data.zip"))
print(url)
with tempfile.TemporaryFile() as f:
    with get(url) as r:
        f.write(r.read())
    z = zipfile.ZipFile(f)
    for i in z.infolist():
        with z.open(i) as s:
            print(i.filename, i.file_size, s.readline(), s.readline())
    kinds = collections.Counter()
    emitters = {}
    with z.open(next(n for n in z.namelist() if n.endswith("SUP_EMETTEUR.txt"))) as s:
        s.readline()
        for line in s:
            c = line.decode("latin-1").split(";")
            kinds[c[1]] += 1
            if not re.match("LTE|GSM|UMTS|5G|FH", c[1]):
                emitters[c[0]] = c[1]
    print(kinds.most_common(80))
    seen = collections.defaultdict(collections.Counter)
    with z.open(next(n for n in z.namelist() if n.endswith("SUP_BANDE.txt"))) as s:
        s.readline()
        for line in s:
            c = line.decode("latin-1").strip().split(";")
            if c[2] in emitters:
                seen[emitters[c[2]]][(c[3], c[4], c[5])] += 1
    for kind, bands in sorted(seen.items(), key=lambda kv: -sum(kv[1].values()))[:40]:
        print(kind, len(bands), bands.most_common(8))

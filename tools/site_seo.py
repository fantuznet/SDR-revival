"""Static metadata for the generated SDR box site (no runtime dependencies)."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

DEFAULT_SHARE_IMAGE = "img/share-default.png"
DASHBOARD_META = {
    "index": (
        "Receiver dashboard replay",
        "Explore the SDR box receiver fleet, station status and live feed in a recorded session of simulated radios.",
    ),
    "guide": (
        "Receiver setup guide replay",
        "Explore the guided radio setup and station planning interface in a recorded session of simulated radios.",
    ),
    "decode": (
        "Signal decoder replay",
        "Inspect recorded SDR decoder panels and sensor results in the browser, using simulated radio signals.",
    ),
    "track": (
        "Tracking and location replay",
        "Explore recorded tracking, antenna direction and location panels using synthetic locations and radio signals.",
    ),
    "spectrum": (
        "Spectrum and reception maps replay",
        "Explore recorded spectrum views and antenna reception maps. Real measurements are marked separately from simulations.",
    ),
    "ham": (
        "Amateur radio tools replay",
        "Explore recorded ham-radio band outlook, operating aids and listening tools in the simulated SDR dashboard.",
    ),
    "lab": (
        "Capture workbench replay",
        "Inspect recorded signal captures and their waterfall views in the browser dashboard, without a radio.",
    ),
    "fleet": (
        "Multi-receiver fleet replay",
        "Explore recorded receiver fleets, station schedules and messages in a simulated SDR dashboard session.",
    ),
    "system": (
        "System diagnostics replay",
        "Inspect recorded system, storage and service diagnostics of the SDR box without connecting a real radio.",
    ),
    "map": (
        "Traffic map replay",
        "Explore the recorded dashboard traffic map using simulated radio signals and made-up positions.",
    ),
    "point": (
        "Antenna pointing replay",
        "Explore the recorded antenna pointing interface and guidance controls with made-up radio locations.",
    ),
    "tx": (
        "Transmit controls replay",
        "Preview the recorded SDR box transmit interface without attaching hardware or sending a radio signal.",
    ),
    "kiosk": (
        "Touchscreen kiosk replay",
        "Preview the SDR box touchscreen kiosk with a recorded session of simulated radios.",
    ),
}


def add_metadata(out: Path, site_url: str, share_pictures: dict[str, str]) -> None:
    """Add search/share metadata and a sitemap; all images must exist in the built site."""
    addresses = []
    escape = html.escape
    for path in sorted([*out.glob("*.html"), *out.glob("dashboard/*.html")]):
        name = path.relative_to(out).as_posix()
        # Ownership verification is a static file, not a content page.
        if name in {"404.html", "googlec1debb472ff377e9.html"}:
            continue
        page = path.read_text(encoding="utf-8")
        title_tag = re.search(r"<title>(.*?)</title>", page)
        about_tag = re.search(r'<meta name="description" content="([^"]*)">', page)
        if not title_tag:
            raise SystemExit(f"site/{name} has no title")
        if name.startswith("dashboard/"):
            label, about = DASHBOARD_META[path.stem]
            title = f"SDR box: {label}"
            page = page.replace(title_tag[0], f"<title>{escape(title)}</title>", 1)
            description_tag = f'<meta name="description" content="{escape(about)}">'
            if about_tag:
                page = page.replace(about_tag[0], description_tag, 1)
            else:
                page = page.replace("</title>", "</title>\n" + description_tag, 1)
        else:
            if not about_tag:
                raise SystemExit(f"site/{name} has no description")
            title = html.unescape(title_tag[1])
            about = html.unescape(about_tag[1])

        address = site_url + re.sub(r"(^|/)index\.html$", r"\1", name)
        addresses.append(address)
        card = f"img/cards/{share_pictures.get(name, 'hero')}.jpg"
        if (out / card).is_file():
            picture = site_url + card
            image_alt = f"Screenshot of the {title} website."
        else:
            if not (out / DEFAULT_SHARE_IMAGE).is_file():
                raise SystemExit("missing static share preview image")
            picture = site_url + DEFAULT_SHARE_IMAGE
            image_alt = "Screenshot of the SDR box simulated receiver dashboard replay."
        tags = [
            f'<link rel="canonical" href="{escape(address)}">',
            f'<link rel="icon" href="{"../" if "/" in name else ""}assets/icon.svg">',
            '<meta property="og:site_name" content="SDR Revival">',
            '<meta property="og:type" content="website">',
            f'<meta property="og:title" content="{escape(title)}">',
            f'<meta property="og:description" content="{escape(about)}">',
            f'<meta property="og:url" content="{escape(address)}">',
            f'<meta property="og:image" content="{escape(picture)}">',
            f'<meta property="og:image:alt" content="{escape(image_alt)}">',
            '<meta name="twitter:card" content="summary_large_image">',
            f'<meta name="twitter:title" content="{escape(title)}">',
            f'<meta name="twitter:description" content="{escape(about)}">',
            f'<meta name="twitter:image" content="{escape(picture)}">',
            f'<meta name="twitter:image:alt" content="{escape(image_alt)}">',
        ]
        if name == "index.html":
            source = {
                "@context": "https://schema.org",
                "@type": "SoftwareSourceCode",
                "name": "SDR Revival (SDR box)",
                "description": about,
                "url": site_url,
                "codeRepository": "https://github.com/fantuznet/SDR-revival",
                "license": "https://github.com/fantuznet/SDR-revival/blob/main/LICENSE",
                "image": picture,
            }
            # Do not let a future HTML description terminate the JSON script element.
            data = json.dumps(source, ensure_ascii=True).replace("<", "\\u003c")
            tags.append(f'<script type="application/ld+json">{data}</script>')
        page = page.replace('<link rel="icon" href="data:,">\n', "", 1)
        page = page.replace("</title>\n", "</title>\n" + "\n".join(tags) + "\n", 1)
        path.write_text(page, encoding="utf-8")

    urls = "\n".join(f"  <url><loc>{escape(address)}</loc></url>" for address in addresses)
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}\n</urlset>\n",
        encoding="utf-8",
    )

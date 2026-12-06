#!/usr/bin/env python3
"""Bygger ett RSS-flöde för Sveriges Radio "Elektroniskt i P2" (programid 4432).

Programmet har två sorters avsnitt, och ingen av källorna är komplett:
  * sändningsavsnitten finns i SR:s avsnitts-API **med** ljud (m4a) men saknas
    ofta i det officiella poddflödet,
  * poddavsnitten finns i det officiella flödet **med** mp3-ljud men har tomma
    `broadcastfiles` i API:t.

Det här skriptet slår ihop båda på avsnitts-id (SR:s `eid` = API:ts `id`),
sorterar nyast först och skriver MAX_ITEMS avsnitt. Ljudet streamas direkt från
SR - inga kopior lagras lokalt.

Användning:  python make_elektroniskt_rss.py [utfil]
Standardutfil: elektroniskt-i-p2.xml i repots rotmapp.
"""

import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

PROGRAM_ID = 4432
API = (
    "https://api.sr.se/api/v2/episodes/index"
    f"?format=json&programid={PROGRAM_ID}&size=100&page={{page}}"
)
OFFICIAL_RSS = "https://public-api.sr.se/rss/elektroniskt-i-p2"
MAX_ITEMS = 15
MAX_PAGES = 5
UA = "elektroniskt-feed/1.0 (+github pages)"
OUT_DEFAULT = Path(__file__).resolve().parents[1] / "elektroniskt-i-p2.xml"
CHANNEL_TITLE = "Elektroniskt i P2"
CHANNEL_LINK = "https://www.sverigesradio.se/poddar/elektroniskt-i-p2"
CHANNEL_DESC = (
    "Elektroniskt i P2 som poddflöde - sändnings- och poddavsnitt, "
    "ljudet streamas direkt från Sveriges Radio."
)
PROGRAM_API = f"https://api.sr.se/api/v2/programs/{PROGRAM_ID}?format=json"


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


def head_length(url: str) -> int:
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            return int(r.headers.get("Content-Length") or 0)
    except Exception:
        return 0


def parse_sr_date(value: str) -> datetime | None:
    """SR levererar '/Date(1792864980000)/' (millisekunder, UTC)."""
    if not value:
        return None
    digits = "".join(c for c in value if c.isdigit())
    if not digits:
        return None
    return datetime.fromtimestamp(int(digits) / 1000, tz=timezone.utc)


def parse_rfc822(value: str) -> datetime | None:
    from email.utils import parsedate_to_datetime

    try:
        return parsedate_to_datetime(value.strip()).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def program_image() -> str:
    """Programbild (full upplösning) från SR:s program-API."""
    try:
        data = fetch_json(PROGRAM_API)
        url = ((data.get("program") or {}).get("programimagetemplate") or "").strip()
        if url:
            return url
    except Exception:
        pass
    return ""


def official_audio() -> dict[str, dict]:
    """eid -> {url, length, duration, image} från det officiella poddflödet."""
    out: dict[str, dict] = {}
    try:
        text = fetch_text(OFFICIAL_RSS)
    except Exception:
        return out
    for item in re.findall(r"<item>(.*?)</item>", text, re.S):
        eid = re.search(r"eid/(\d+)", item)
        enc = re.search(r'<enclosure[^>]*url="([^"]+)"[^>]*(?:length="(\d+)")?', item)
        if not eid or not enc:
            continue
        dur = re.search(r"<itunes:duration>(\d+)</itunes:duration>", item)
        img = re.search(r'<itunes:image[^>]*href="([^"]+)"', item)
        out[eid.group(1)] = {
            "url": enc.group(1),
            "length": int(enc.group(2) or 0),
            "duration": int(dur.group(1)) if dur else 0,
            "image": img.group(1) if img else "",
        }
    return out


def collect_episodes() -> list[dict]:
    """Slår ihop API + officiellt flöde på avsnitts-id, nyast först."""
    pod = official_audio()
    episodes: list[dict] = []
    seen: set[str] = set()
    page = 1
    while len(episodes) < MAX_ITEMS and page <= MAX_PAGES:
        data = fetch_json(API.format(page=page))
        batch = data.get("episodes") or []
        for ep in batch:
            ep_id = str(ep.get("id") or "").strip()
            if not ep_id or ep_id in seen:
                continue
            files = (ep.get("broadcast") or {}).get("broadcastfiles") or []
            api_audio = (files[0].get("url") or "").strip() if files else ""
            pod_audio = (pod.get(ep_id) or {}).get("url", "")
            if not api_audio and not pod_audio:
                continue  # avsnitt utan ljud någonstans - hoppa över
            seen.add(ep_id)
            episodes.append(
                {
                    "id": ep_id,
                    "title": (ep.get("title") or "").strip(),
                    "description": (ep.get("description") or "").strip(),
                    "link": (ep.get("url") or "").strip(),
                    "image": (ep.get("imageurl") or "").strip(),
                    "pub": parse_sr_date(ep.get("publishdateutc") or "")
                    or parse_sr_date((files[0].get("publishdateutc") if files else "") or ""),
                    "audio_url": api_audio or pod_audio,
                    "audio_length": int((files[0].get("filesize") if files else 0) or 0)
                    or int((pod.get(ep_id) or {}).get("length", 0)),
                    "duration": int((files[0].get("duration") if files else 0) or 0)
                    or int((pod.get(ep_id) or {}).get("duration", 0)),
                }
            )
        total_pages = int((data.get("pagination") or {}).get("totalpages") or 1)
        if not batch or page >= total_pages:
            break
        page += 1

    episodes.sort(key=lambda e: e["pub"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return episodes[:MAX_ITEMS]


def audio_type(url: str) -> str:
    return "audio/mpeg" if url.lower().split("?")[0].endswith(".mp3") else "audio/mp4"


def build(episodes: list[dict]) -> str:
    # lastBuildDate = nyaste avsnittets tid: filen är stabil och ändras bara
    # när ett nytt avsnitt faktiskt dykt upp.
    dates = [e["pub"] for e in episodes if e.get("pub")]
    build_date = max(dates) if dates else datetime.now(timezone.utc)
    image_url = program_image() or next((e["image"] for e in episodes if e.get("image")), "")

    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'
        ' xmlns:content="http://purl.org/rss/1.0/modules/content/">',
        "  <channel>",
        f"    <title>{escape(CHANNEL_TITLE)}</title>",
        f"    <link>{escape(CHANNEL_LINK)}</link>",
        f"    <description>{escape(CHANNEL_DESC)}</description>",
        "    <language>sv</language>",
    ]
    if image_url:
        lines += [
            "    <image>",
            f"      <url>{escape(image_url)}</url>",
            f"      <title>{escape(CHANNEL_TITLE)}</title>",
            f"      <link>{escape(CHANNEL_LINK)}</link>",
            "    </image>",
            f'    <itunes:image href="{escape(image_url)}"/>',
        ]
    lines += [
        "    <itunes:author>Sveriges Radio</itunes:author>",
        "    <itunes:explicit>no</itunes:explicit>",
        '    <itunes:category text="Music"/>',
        f"    <lastBuildDate>{format_datetime(build_date)}</lastBuildDate>",
    ]

    for ep in episodes:
        audio_url = ep["audio_url"]
        if not audio_url:
            continue
        length = ep["audio_length"] or head_length(audio_url)
        lines.append("    <item>")
        lines.append(f"      <title>{escape(ep['title'])}</title>")
        if ep["description"]:
            lines.append(f"      <description>{escape(ep['description'])}</description>")
        if ep["link"]:
            lines.append(f"      <link>{escape(ep['link'])}</link>")
        lines.append(f'      <guid isPermaLink="false">elektroniskt-{escape(ep["id"])}</guid>')
        if ep["pub"]:
            lines.append(f"      <pubDate>{format_datetime(ep['pub'])}</pubDate>")
        lines.append(
            f'      <enclosure url="{escape(audio_url)}" length="{length}" '
            f'type="{audio_type(audio_url)}"/>'
        )
        if ep["duration"]:
            lines.append(f"      <itunes:duration>{ep['duration']}</itunes:duration>")
        if ep["image"]:
            lines.append(f'      <itunes:image href="{escape(ep["image"])}"/>')
        lines.append("    </item>")

    lines += ["  </channel>", "</rss>", ""]
    return "\n".join(lines)


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT_DEFAULT
    episodes = collect_episodes()
    xml = build(episodes)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(xml, encoding="utf-8", newline="\n")
    items = xml.count("<item>")
    print(f"OK {out} - {items} avsnitt, {len(xml.encode('utf-8'))} byte")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
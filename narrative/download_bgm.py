#!/usr/bin/env python3
"""Download YouTube audio (playlist / video / search) into bgm/ as MP3."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse


AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}


def load_config(path: str | None) -> dict:
    cfg_path = Path(path) if path else Path(__file__).resolve().parent / "config.json"
    if cfg_path.is_file():
        with open(cfg_path, encoding="utf-8") as f:
            return json.load(f)
    return {"bgm_dir": str(Path(__file__).resolve().parent / "bgm")}


def is_search_url(url: str) -> bool:
    u = urlparse(url)
    return "youtube.com" in (u.netloc or "") and (
        u.path.startswith("/results") or "search_query" in (u.query or "")
    )


def extract_search_query(url: str) -> str:
    qs = parse_qs(urlparse(url).query)
    q = (qs.get("search_query") or qs.get("q") or [""])[0]
    return q.strip() or url


def existing_stems(bgm_dir: Path) -> set[str]:
    stems: set[str] = set()
    if not bgm_dir.is_dir():
        return stems
    for p in bgm_dir.iterdir():
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS:
            stems.add(p.stem.lower())
    return stems


def build_ydl_opts(
    bgm_dir: Path,
    cookies_from_browser: str | None,
    count: int | None,
    is_search: bool,
) -> dict:
    outtmpl = str(bgm_dir / "%(title).180B [%(id)s].%(ext)s")
    opts: dict = {
        "format": "bestaudio/best",
        "outtmpl": outtmpl,
        "noplaylist": False,
        "ignoreerrors": True,
        "quiet": False,
        "no_warnings": False,
        "writethumbnail": False,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ],
    }
    if cookies_from_browser:
        opts["cookiesfrombrowser"] = (cookies_from_browser,)
    if is_search and count:
        opts["playlistend"] = count
    elif count:
        opts["playlistend"] = count
    return opts


def resolve_url(url: str, count: int) -> tuple[str, bool]:
    """Return (yt-dlp URL, is_search). Search pages become ytsearchN:query."""
    if is_search_url(url):
        query = extract_search_query(url)
        n = max(1, count)
        return f"ytsearch{n}:{query}", True
    return url, False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download BGM from YouTube playlist / video / search into bgm/"
    )
    parser.add_argument("url", help="Playlist, video, or YouTube search results URL")
    parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parent / "config.json"),
        help="Path to config.json",
    )
    parser.add_argument(
        "--cookies-from-browser",
        metavar="BROWSER",
        help="Browser for cookies: chrome | edge | firefox | chromium",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=20,
        help="Max items for playlist/search (default: 20)",
    )
    parser.add_argument(
        "--bgm-dir",
        default=None,
        help="Override bgm output directory",
    )
    args = parser.parse_args()

    try:
        import yt_dlp
    except ImportError:
        print("yt-dlp not installed. Run: pip install yt-dlp", file=sys.stderr)
        return 1

    cfg = load_config(args.config)
    bgm_dir = Path(args.bgm_dir or cfg.get("bgm_dir") or "bgm")
    bgm_dir.mkdir(parents=True, exist_ok=True)

    ydl_url, is_search = resolve_url(args.url, args.count)
    before = existing_stems(bgm_dir)
    opts = build_ydl_opts(
        bgm_dir,
        args.cookies_from_browser,
        None if is_search else args.count,
        is_search,
    )

    print(f"BGM dir: {bgm_dir}")
    print(f"Source:  {ydl_url}")
    if args.cookies_from_browser:
        print(f"Cookies: {args.cookies_from_browser}")
    else:
        print("WARNING: no --cookies-from-browser — YouTube may block downloads")

    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([ydl_url])

    after = existing_stems(bgm_dir)
    added = sorted(after - before)
    print(f"\nDone. New stems in bgm: {len(added)}")
    for name in added[:30]:
        print(f"  + {name}")
    if len(added) > 30:
        print(f"  ... and {len(added) - 30} more")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

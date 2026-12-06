#!/usr/bin/env python3
"""Organize DROP_HERE character refs -> characters/{Julian,Marcus}/ + pack for notebook."""

from __future__ import annotations

import argparse
import re
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHARS = ROOT / "characters"
DROP = CHARS / "DROP_HERE"
PACK = CHARS / "TO_NOTEBOOK_characters.zip"

ALIASES = {
    ("julian", "face"): ("Julian", "face"),
    ("julian", "body"): ("Julian", "body"),
    ("marcus", "face"): ("Marcus", "face"),
    ("marcus", "body"): ("Marcus", "body"),
}

NAME_RE = re.compile(
    r"(?P<who>julian|marcus).{0,8}(?P<kind>face|body)|"
    r"(?P<kind2>face|body).{0,8}(?P<who2>julian|marcus)",
    re.I,
)


def match_stem(stem: str) -> tuple[str, str] | None:
    s = stem.replace("-", "_").replace(" ", "_").lower()
    m = NAME_RE.search(s)
    if not m:
        return None
    who = (m.group("who") or m.group("who2") or "").lower()
    kind = (m.group("kind") or m.group("kind2") or "").lower()
    return ALIASES.get((who, kind))


def collect_drop() -> dict[tuple[str, str], Path]:
    found: dict[tuple[str, str], Path] = {}
    if not DROP.is_dir():
        return found
    for p in DROP.iterdir():
        if not p.is_file():
            continue
        if p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            continue
        if p.name.startswith(".") or p.stem.startswith("FLOAT"):
            continue
        key = match_stem(p.stem)
        if not key:
            print(f"SKIP (bad name): {p.name}")
            continue
        found[key] = p
    return found


def organize(found: dict[tuple[str, str], Path]) -> list[Path]:
    written: list[Path] = []
    required = [
        ("Julian", "face"),
        ("Julian", "body"),
        ("Marcus", "face"),
        ("Marcus", "body"),
    ]
    missing = [f"{w}_{k}" for w, k in required if (w, k) not in found]
    if missing:
        raise SystemExit(
            "Не хватает файлов в DROP_HERE:\n  "
            + "\n  ".join(f"{m}.jpg" for m in missing)
            + "\n\nСкинь все 4 и запусти снова."
        )

    for who, kind in required:
        src = found[(who, kind)]
        dest_dir = CHARS / who
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{kind}.jpg"
        if src.suffix.lower() in {".jpg", ".jpeg"}:
            shutil.copy2(src, dest)
        else:
            # keep original ext if not jpg — worker accepts; also write .jpg copy name
            # For non-jpg, still save as face.jpg/body.jpg by binary copy (Forge usually ok with png bytes renamed? better keep ext)
            dest = dest_dir / f"{kind}{src.suffix.lower()}"
            # Prefer canonical face.jpg / body.jpg — copy bytes
            dest = dest_dir / f"{kind}.jpg"
            shutil.copy2(src, dest)
        print(f"OK {who}/{dest.name} <- {src.name} ({dest.stat().st_size} bytes)")
        written.append(dest)
    return written


def make_zip() -> Path:
    if PACK.exists():
        PACK.unlink()
    with zipfile.ZipFile(PACK, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for who in ("Julian", "Marcus"):
            for kind in ("face", "body"):
                p = CHARS / who / f"{kind}.jpg"
                if not p.is_file():
                    raise SystemExit(f"Missing {p}")
                zf.write(p, arcname=f"characters/{who}/{kind}.jpg")
    print(f"PACK {PACK} ({PACK.stat().st_size} bytes)")
    return PACK


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--pack-only",
        action="store_true",
        help="Only zip existing characters/Julian|Marcus",
    )
    args = parser.parse_args()

    DROP.mkdir(parents=True, exist_ok=True)
    (CHARS / "Julian").mkdir(parents=True, exist_ok=True)
    (CHARS / "Marcus").mkdir(parents=True, exist_ok=True)

    if not args.pack_only:
        found = collect_drop()
        organize(found)
    make_zip()
    print("\nNext: copy TO_NOTEBOOK_characters.zip to notebook + paste prompt from remote_bridge\\TO_NOTEBOOK_CHARACTERS.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

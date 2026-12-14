#!/usr/bin/env python3
"""BrainzPod Library Manager.

Prune the canonical library while keeping chosen albums and playlists, archive
everything else instead of deleting it, update the manifest, retire other
playlists, and optionally clean stale entries from iTunes.

CLI examples:
  python library_manager.py --list
  python library_manager.py --dry-run --keep-album "Muse|Black Holes and Revelations" \
      --keep-playlist "16×2=8.json"
  python library_manager.py --prune --itunes --keep-album "Muse|Black Holes and Revelations" \
      --keep-playlist "16×2=8.json"
  python library_manager.py --restore "Music/_Archive_2026-12-13_120000"
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path

import sync

ARCHIVE_PREFIX = "_Archive_"
ALBUM_SEP = "|"


# ---------------------------------------------------------------------------
# State / catalogs
# ---------------------------------------------------------------------------

def norm(text):
    return sync.clean_str(text or "")


def load_state():
    lib = sync.load_library()
    playlists = {}
    pdir = sync.playlists_dir()
    if pdir.exists():
        for path in sorted(pdir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            playlists[path.name] = {
                "name": data.get("name") or path.stem,
                "tracks": list(data.get("tracks") or []),
                "path": path,
            }
    return lib, playlists


def album_catalog(lib):
    groups = defaultdict(list)
    for key, record in lib.get("tracks", {}).items():
        groups[(record.get("artist") or "", record.get("album") or "")].append(key)
    items = [
        {"artist": artist, "album": album, "count": len(keys), "keys": keys}
        for (artist, album), keys in groups.items()
    ]
    items.sort(key=lambda item: (-item["count"], item["artist"].lower(), item["album"].lower()))
    return items


def playlist_catalog(playlists, lib):
    items = []
    for filename, data in playlists.items():
        keys = data["tracks"]
        mapped = sum(1 for key in keys if key in lib.get("tracks", {}))
        items.append({
            "filename": filename,
            "name": data["name"],
            "count": len(keys),
            "mapped": mapped,
        })
    items.sort(key=lambda item: item["name"].lower())
    return items


def resolve_album_selection(text):
    """Return (artist_norm, album_norm); artist may be empty to match album only."""
    if ALBUM_SEP in text:
        artist, album = text.split(ALBUM_SEP, 1)
        return norm(artist), norm(album)
    return "", norm(text)


def resolve_playlist_selection(text, playlists):
    """Accept a filename, a playlist name, or a name without .json (case-insensitive)."""
    text = (text or "").strip()
    if not text:
        return None
    if text in playlists:
        return text
    if not text.lower().endswith(".json") and f"{text}.json" in playlists:
        return f"{text}.json"
    wanted = text.lower()
    for filename, data in playlists.items():
        if data["name"].strip().lower() == wanted or filename.lower() == wanted:
            return filename
    return None


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def plan_prune(lib, playlists, keep_album_texts, keep_playlist_texts):
    catalog = album_catalog(lib)
    warnings = []
    keep_keys = set()
    matched_albums = []

    for text in keep_album_texts:
        artist_norm, album_norm = resolve_album_selection(text)
        matches = [
            item for item in catalog
            if (not artist_norm or norm(item["artist"]) == artist_norm)
            and (not album_norm or norm(item["album"]) == album_norm)
        ]
        if not matches:
            warnings.append(f"Album not found: {text}")
            continue
        for item in matches:
            keep_keys.update(item["keys"])
            matched_albums.append(f'{item["artist"]} — {item["album"]} ({item["count"]})')

    kept_playlists = []
    for text in keep_playlist_texts:
        filename = resolve_playlist_selection(text, playlists)
        if filename is None:
            warnings.append(f"Playlist not found: {text}")
            continue
        kept_playlists.append(filename)
        for key in playlists[filename]["tracks"]:
            if key in lib.get("tracks", {}):
                keep_keys.add(key)
            else:
                warnings.append(f"Playlist {filename} references a track not in the library: {key}")

    if not keep_keys:
        raise ValueError("Nothing would be kept; refusing to prune the whole library.")

    tracks = lib.get("tracks", {})
    kept = []
    moved = []
    missing = []
    moved_bytes = 0
    for key, record in tracks.items():
        path = sync.MUSIC_DIR / (record.get("path") or "")
        entry = {
            "key": key,
            "title": record.get("title") or "",
            "artist": record.get("artist") or "",
            "album": record.get("album") or "",
            "path": record.get("path") or "",
        }
        if key in keep_keys:
            kept.append(entry)
        elif not path.is_file():
            missing.append(entry)
        else:
            try:
                moved_bytes += path.stat().st_size
            except OSError:
                pass
            moved.append(entry)

    return {
        "keep_album_texts": list(keep_album_texts),
        "keep_playlist_texts": list(keep_playlist_texts),
        "matched_albums": matched_albums,
        "kept_playlists": kept_playlists,
        "keep_keys": sorted(keep_keys),
        "kept": kept,
        "moved": moved,
        "missing": missing,
        "moved_bytes": moved_bytes,
        "warnings": warnings,
    }


def _archive_path():
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    base = sync.MUSIC_DIR / f"{ARCHIVE_PREFIX}{stamp}"
    candidate = base
    n = 1
    while candidate.exists():
        n += 1
        candidate = sync.MUSIC_DIR / f"{ARCHIVE_PREFIX}{stamp}_{n}"
    return candidate


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _record_json(key, record):
    return {
        "key": key,
        "path": record.get("path") or "",
        "title": record.get("title") or "",
        "artist": record.get("artist") or "",
        "album": record.get("album") or "",
        "duration": record.get("duration"),
        "itunes_persistent_id": record.get("itunes_persistent_id"),
    }


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def execute_prune(lib, playlists, plan, itunes=False):
    archive = _archive_path()
    archive_library = archive / "Library"
    archive_manifest = archive / "Manifest"
    archive_playlists = archive / "Playlists"
    archive_manifest.mkdir(parents=True, exist_ok=True)
    archive_playlists.mkdir(parents=True, exist_ok=True)

    # Backups first: the manifest and every playlist.
    manifest_path = sync.manifest_path()
    if manifest_path.is_file():
        shutil.copy2(manifest_path, archive_manifest / manifest_path.name)
    for filename, data in playlists.items():
        shutil.copy2(data["path"], archive_playlists / filename)

    report = {
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "archive": str(archive),
        "keep_albums": plan["matched_albums"],
        "keep_playlists": plan["kept_playlists"],
        "kept": [],
        "moved": [],
        "missing": [],
        "warnings": list(plan["warnings"]),
        "itunes": None,
    }

    # Keep a full record of what stays, for restore/audit.
    kept_records = []
    for key in plan["keep_keys"]:
        record = lib.get("tracks", {}).get(key)
        if record:
            kept_records.append(_record_json(key, record))
    report["kept"] = kept_records

    # Move non-kept files into the archive, preserving the relative path.
    for key in [item["key"] for item in plan["moved"]]:
        record = lib.get("tracks", {}).get(key)
        if not record:
            continue
        rel = Path(record.get("path") or "")
        source = sync.MUSIC_DIR / rel
        # Record paths already start with "Library/", so archive/Library/<rel>
        # would duplicate the folder. Keep one Library level.
        dest = archive / rel if rel.parts and rel.parts[0].lower() == "library" else archive_library / rel
        if not source.is_file():
            report["missing"].append(_record_json(key, record))
            lib.get("tracks", {}).pop(key, None)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
        report["moved"].append({
            **_record_json(key, record),
            "archive_path": str(dest),
        })
        lib.get("tracks", {}).pop(key, None)

    # Remove any records that were already missing.
    for item in plan["missing"]:
        lib.get("tracks", {}).pop(item["key"], None)
        report["missing"].append(item)

    # Save the pruned manifest.
    sync.save_library(lib)

    # Keep selected playlists, retired playlists go to the archive.
    kept_playlist_files = set(plan["kept_playlists"])
    for filename, data in list(playlists.items()):
        path = data["path"]
        if filename in kept_playlist_files:
            kept_tracks = [key for key in data["tracks"] if key in lib.get("tracks", {})]
            _write_json(path, {"name": data["name"], "tracks": kept_tracks})
        else:
            try:
                path.unlink()
            except OSError:
                pass

    # Move leftover non-audio files (orphan covers) from folders with no audio,
    # then remove empty folders.
    audio_suffixes = {".mp3", ".m4a", ".mp4", ".aac", ".flac", ".wav", ".aiff"}
    root = sync.library_dir()
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        folder = Path(dirpath)
        if folder == root:
            continue
        has_audio = any((folder / name).suffix.lower() in audio_suffixes for name in filenames)
        if not has_audio:
            for name in filenames:
                source = folder / name
                try:
                    rel = source.relative_to(sync.MUSIC_DIR)
                except ValueError:
                    rel = Path("Orphans") / name
                dest = archive / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.move(str(source), str(dest))
                except OSError:
                    pass
        try:
            folder.rmdir()
        except OSError:
            pass

    # iTunes: import_to_itunes removes entries whose files are gone under
    # MUSIC_DIR, adds the kept library, and recreates the kept playlist.
    if itunes:
        try:
            result = sync.import_to_itunes(delete_duplicates=True)
        except Exception as exc:
            result = {"error": str(exc)}
        report["itunes"] = result

    _write_json(archive / "prune_report.json", report)
    return report


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------

def restore_archive(archive_text, itunes=False):
    archive = Path(archive_text)
    if not archive.is_absolute():
        archive = (sync.MUSIC_DIR / archive).resolve()
    report_path = archive / "prune_report.json"
    if not report_path.is_file():
        raise ValueError(f"No prune_report.json in {archive}")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    lib = sync.load_library()
    restored = 0
    skipped = 0

    for item in report.get("moved", []):
        rel = Path(item.get("path") or "")
        source = archive / rel
        if not source.is_file():
            source = archive / "Library" / rel
        dest = sync.MUSIC_DIR / rel
        if not source.is_file():
            continue
        if dest.exists():
            skipped += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
        key = item.get("key")
        if key:
            lib.setdefault("tracks", {})[key] = {
                "path": item.get("path"),
                "title": item.get("title"),
                "artist": item.get("artist"),
                "album": item.get("album"),
                "duration": item.get("duration"),
                "itunes_persistent_id": item.get("itunes_persistent_id"),
            }
        restored += 1

    sync.save_library(lib)

    # Playlists are restored beside the current ones; don't overwrite a live file.
    backup_dir = archive / "Playlists"
    if backup_dir.is_dir():
        target_dir = sync.playlists_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        for path in backup_dir.glob("*.json"):
            dest = target_dir / path.name
            if dest.exists():
                dest = target_dir / f"{path.stem}.restored.json"
            shutil.copy2(path, dest)

    result = {"restored": restored, "skipped": skipped, "itunes": None}
    if itunes:
        try:
            result["itunes"] = sync.import_to_itunes(delete_duplicates=True)
        except Exception as exc:
            result["itunes"] = {"error": str(exc)}
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _print_catalog(lib, playlists):
    print("ALBUMS")
    for item in album_catalog(lib):
        print(f'{item["count"]:3}  {item["artist"]} — {item["album"]}')
    print("\nPLAYLISTS")
    for item in playlist_catalog(playlists, lib):
        print(f'{item["mapped"]:3}/{item["count"]:<3}  {item["name"]}  [{item["filename"]}]')


def _print_plan(plan):
    print(f'Keep albums: {", ".join(plan["matched_albums"]) or "(none)"}')
    print(f'Keep playlists: {", ".join(plan["kept_playlists"]) or "(none)"}')
    print(f'Kept tracks: {len(plan["kept"])}')
    print(f'Move to archive: {len(plan["moved"])} files, {plan["moved_bytes"] / (1024 * 1024):.1f} MB')
    print(f'Missing files: {len(plan["missing"])}')
    for warning in plan["warnings"]:
        print(f"WARNING: {warning}")
    if plan["moved"]:
        print("\nFirst files to move:")
        for item in plan["moved"][:25]:
            print(f'  {item["artist"]} — {item["title"]}')


def main(argv=None):
    parser = argparse.ArgumentParser(description="BrainzPod Library Manager")
    parser.add_argument("--list", action="store_true", help="List albums and playlists")
    parser.add_argument("--keep-album", action="append", default=[], metavar="ARTIST|ALBUM")
    parser.add_argument("--keep-playlist", action="append", default=[], metavar="NAME")
    parser.add_argument("--dry-run", action="store_true", help="Show the plan without moving anything")
    parser.add_argument("--prune", action="store_true", help="Move non-kept tracks to the archive")
    parser.add_argument("--itunes", action="store_true", help="Run iTunes import/cleanup after pruning")
    parser.add_argument("--restore", metavar="ARCHIVE", help="Restore a previous archive")
    parser.add_argument("--gui", action="store_true", help="Open the graphical manager")
    args = parser.parse_args(argv)

    if args.gui:
        try:
            from library_manager_gui import run_gui
        except Exception as exc:
            print(f"GUI unavailable: {exc}")
            return 2
        run_gui()
        return 0

    lib, playlists = load_state()

    if args.restore:
        result = restore_archive(args.restore, itunes=args.itunes)
        print(json.dumps(result, indent=2))
        return 0

    if args.list or not (args.keep_album or args.keep_playlist):
        _print_catalog(lib, playlists)
        if not (args.keep_album or args.keep_playlist):
            print("\nPass --keep-album/--keep-playlist with --dry-run or --prune.")
            return 0 if args.list else 1

    plan = plan_prune(lib, playlists, args.keep_album, args.keep_playlist)
    _print_plan(plan)

    if args.prune and not args.dry_run:
        report = execute_prune(lib, playlists, plan, itunes=args.itunes)
        print(f'\nArchived to: {report["archive"]}')
        print(f'Kept: {len(report["kept"])}  Moved: {len(report["moved"])}  Missing: {len(report["missing"])}')
        if report.get("itunes") is not None:
            print(f'iTunes: {json.dumps(report["itunes"])[:500]}')
    elif not args.dry_run:
        print("\nDry run only. Pass --prune to execute.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

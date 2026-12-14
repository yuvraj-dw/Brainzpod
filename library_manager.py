#!/usr/bin/env python3
"""BrainzPod Library Manager.

Keep chosen albums and playlists, permanently delete everything else, update the
manifest, retire other playlists, and optionally clean stale entries from
iTunes. There is no archive: pruning is final.

CLI examples:
  python library_manager.py --list
  python library_manager.py --dry-run --keep-album "Muse|Black Holes and Revelations" \
      --keep-playlist "16x2=8.json"
  python library_manager.py --prune --itunes --keep-album "Muse|Black Holes and Revelations" \
      --keep-playlist "16x2=8.json"
"""

from __future__ import annotations

import argparse
import json
import os
import time
from collections import defaultdict
from pathlib import Path

import sync

ALBUM_SEP = "|"
AUDIO_SUFFIXES = {".mp3", ".m4a", ".mp4", ".aac", ".flac", ".wav", ".aiff"}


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

def plan_prune(lib, playlists, keep_album_texts, keep_playlist_texts,
               protect_playlist_tracks=True, allow_empty=False):
    """Plan a prune.

    By default a kept playlist also protects every track it references (the
    CLI contract). Pass ``protect_playlist_tracks=False`` for the GUI's
    delete-selection model: kept playlist files survive, but tracks from
    deleted albums are removed from them.

    ``allow_empty`` lets the GUI delete every track after its own destructive
    confirmation. Without it the manager refuses to empty the whole library.
    """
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
            if key not in lib.get("tracks", {}):
                warnings.append(f"Playlist {filename} references a track not in the library: {key}")
            elif protect_playlist_tracks:
                keep_keys.add(key)

    if not keep_keys and not allow_empty:
        raise ValueError("Nothing would be kept; refusing to delete the whole library.")

    tracks = lib.get("tracks", {})
    kept = []
    deleted = []
    missing = []
    deleted_bytes = 0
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
                deleted_bytes += path.stat().st_size
            except OSError:
                pass
            deleted.append(entry)

    return {
        "keep_album_texts": list(keep_album_texts),
        "keep_playlist_texts": list(keep_playlist_texts),
        "matched_albums": matched_albums,
        "kept_playlists": kept_playlists,
        "keep_keys": sorted(keep_keys),
        "kept": kept,
        "deleted": deleted,
        "missing": missing,
        "deleted_bytes": deleted_bytes,
        "retired_playlists": sorted(
            name for name in playlists if name not in set(kept_playlists)
        ),
        "warnings": warnings,
    }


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
    """Delete every non-kept track permanently and prune the manifest."""
    report = {
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "keep_albums": plan["matched_albums"],
        "keep_playlists": plan["kept_playlists"],
        "kept": [],
        "deleted": [],
        "deleted_bytes": 0,
        "missing": [],
        "errors": [],
        "warnings": list(plan["warnings"]),
        "itunes": None,
    }

    report["kept"] = [
        _record_json(key, lib["tracks"][key])
        for key in plan["keep_keys"]
        if key in lib.get("tracks", {})
    ]

    # Delete non-kept files. A file that cannot be removed keeps its manifest
    # entry so the library never points at a track that is still on disk.
    for key in [item["key"] for item in plan["deleted"]]:
        record = lib.get("tracks", {}).get(key)
        if not record:
            continue
        path = sync.MUSIC_DIR / (record.get("path") or "")
        if not path.is_file():
            report["missing"].append(_record_json(key, record))
            lib["tracks"].pop(key, None)
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        try:
            path.unlink()
        except OSError as exc:
            error = {"path": str(path), "error": str(exc), **_record_json(key, record)}
            report["errors"].append(error)
            continue
        report["deleted"].append(_record_json(key, record))
        report["deleted_bytes"] += size
        lib["tracks"].pop(key, None)

    # Records whose files were already gone.
    for item in plan["missing"]:
        lib.get("tracks", {}).pop(item["key"], None)
        report["missing"].append(item)

    sync.save_library(lib)

    # Keep selected playlists (pruned to surviving tracks); delete the rest.
    kept_playlist_files = set(plan["kept_playlists"])
    for filename, data in list(playlists.items()):
        path = data["path"]
        if filename in kept_playlist_files:
            kept_tracks = [key for key in data["tracks"] if key in lib.get("tracks", {})]
            _write_json(path, {"name": data["name"], "tracks": kept_tracks})
        else:
            try:
                path.unlink()
            except OSError as exc:
                report["errors"].append({"path": str(path), "error": str(exc)})

    # Delete leftover cover art in folders that no longer hold audio, then
    # remove the empty folders themselves.
    root = sync.library_dir()
    for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
        folder = Path(dirpath)
        if folder == root:
            continue
        has_audio = any((folder / name).suffix.lower() in AUDIO_SUFFIXES for name in filenames)
        if not has_audio:
            for name in filenames:
                try:
                    (folder / name).unlink()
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

    return report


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
    print(f'Delete permanently: {len(plan["deleted"])} files, '
          f'{plan["deleted_bytes"] / (1024 * 1024):.1f} MB')
    print(f'Missing files: {len(plan["missing"])}')
    print(f'Retire playlists: {", ".join(plan["retired_playlists"]) or "(none)"}')
    for warning in plan["warnings"]:
        print(f"WARNING: {warning}")
    if plan["deleted"]:
        print("\nFirst files to delete:")
        for item in plan["deleted"][:25]:
            print(f'  {item["artist"]} — {item["title"]}')


def main(argv=None):
    parser = argparse.ArgumentParser(description="BrainzPod Library Manager")
    parser.add_argument("--list", action="store_true", help="List albums and playlists")
    parser.add_argument("--keep-album", action="append", default=[], metavar="ARTIST|ALBUM")
    parser.add_argument("--keep-playlist", action="append", default=[], metavar="NAME")
    parser.add_argument("--dry-run", action="store_true", help="Show the plan without deleting anything")
    parser.add_argument("--prune", action="store_true", help="Permanently delete non-kept tracks")
    parser.add_argument("--itunes", action="store_true", help="Run iTunes import/cleanup after pruning")
    args = parser.parse_args(argv)

    lib, playlists = load_state()

    if args.list or not (args.keep_album or args.keep_playlist):
        _print_catalog(lib, playlists)
        if not (args.keep_album or args.keep_playlist):
            print("\nPass --keep-album/--keep-playlist with --dry-run or --prune.")
            return 0 if args.list else 1

    plan = plan_prune(lib, playlists, args.keep_album, args.keep_playlist)
    _print_plan(plan)

    if args.prune and not args.dry_run:
        report = execute_prune(lib, playlists, plan, itunes=args.itunes)
        print(f'\nKept: {len(report["kept"])}  Deleted: {len(report["deleted"])}  '
              f'Missing: {len(report["missing"])}  Errors: {len(report["errors"])}')
        if report.get("itunes") is not None:
            print(f'iTunes: {json.dumps(report["itunes"])[:500]}')
    elif not args.dry_run:
        print("\nDry run only. Pass --prune to delete permanently.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

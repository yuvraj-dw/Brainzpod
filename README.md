# BrainzPod

Sync your [Last.fm](https://www.last.fm/) and [ListenBrainz](https://listenbrainz.org/) recommendation playlists, download pristine audio from **JioSaavn** (primary) and **YouTube** (via yt-dlp fallback), embed accurate iTunes metadata + album art, and organize everything into ready-to-sync playlist folders.

Works with iPods, Rockbox, Foobar2000, iTunes / Apple Music, Jellyfin, and any offline music library.

---

## Table of Contents

- [Features](#features)
- [Folder Structure](#folder-structure)
- [Installation](#installation)
  - [Requirements](#requirements)
  - [FFmpeg](#ffmpeg)
  - [Python Dependencies](#python-dependencies)
- [Configuration](#configuration)
- [GUI](#gui)
- [Usage](#usage)
  - [Generate & Sync Last.fm Playlists](#generate--sync-lastfm-playlists)
  - [Download a Single Song](#download-a-single-song)
  - [Download an Album](#download-an-album)
  - [Import a Playlist from URL](#import-a-playlist-from-url)
  - [Library Manager](#library-manager)
- [Supported Playlist Sources](#supported-playlist-sources)
- [How It Works](#how-it-works)
- [Why BrainzPod Exists](#why-brainzpod-exists)
- [Troubleshooting](#troubleshooting)
- [Disclaimer](#disclaimer)
- [Credits](#credits)

---

## Features

- **Dual-Provider Downloading** — Fetches original 320kbps audio streams from JioSaavn first for maximum quality, seamlessly falling back to `yt-dlp` (`.mp3`) if the track isn't available.
- **Strict Multi-Factor Verification** — Searches JioSaavn by Artist + Title and verifies candidates against official iTunes track lengths, artist names (with diacritic/accent normalization), and title matching. Completely eliminates wrong-song downloads.
- **Explicit-First Selection** — When JioSaavn has both clean and explicit releases, the explicit version is chosen. If only a clean release exists, that is still used.
- **Unified GUI & Library Manager** - One PyQt6 window for downloads, playlist stations, playlist links, library pruning, settings, and a colourised console. Tick the albums or playlists you want gone; everything else is kept, and iTunes is cleaned up.
- **Interactive Playlist Generator Menu** — Select from Last.fm Recommendations, Weekly Charts, Mix (Weekly Jams), Neighbours (taste-match), Library Rotation, or ListenBrainz custom playlists.
- **Dynamic Track Limits** — Adjust playlist track counts on the fly (e.g. typing `limit 50` in the menu), via CLI (`--limit 50`), or persistently in `config.json`.
- **Download Single Songs & Full Albums** — Search and download by name or paste an album URL.
- **Import Playlists from External Sources** — Parse track lists from YouTube, Apple Music, Spotify, and JioSaavn playlist URLs.
- **Advanced Metadata & Lyrics Embedding** — iTunes-grade ID3/MP4 tags including Title, Artist, Album, Album Artist, Track/Disc Number (`TRCK`/`TPOS`), Genre, Year, Cover Art (500x500 or 1000x1000 resolution), and **synced LRC lyrics** (`USLT` / MP4 `©lyr`) from LRCLIB when available, with plain lyrics as the fallback.
- **Download Verification & Silence Trim** — an optional Shazam fingerprint check rejects mislabeled audio (including same-length B-sides), and leading silence is trimmed so LRC timestamps line up with playback.
- **Preserved Album Ordering** — Album tracks are sorted by disc & track number, tagged with `TRCK`/`TPOS`, and saved with zero-padded filenames (`01 - Track.mp3`, or `1-01 - Track.mp3` for multi-disc releases).
- **Album Artist Support** — Groups soundtracks and compilations correctly in iPods/iTunes, preventing multi-artist albums (e.g. Bollywood soundtracks) from splitting.
- **One Copy Per Recording** — All downloads land in a canonical `Library/`; playlists are manifests, not file copies.
- **Smart Metadata Priority** — Spotify (640px art) → JioSaavn → Last.fm → iTunes, so regional releases and missing iTunes entries still get full metadata.
- **iTunes Dedupe** — A Windows COM importer adds only missing tracks, builds playlists, and removes duplicate library entries (and their files) idempotently.
- **No Streaming Subscriptions Required** — Uses freely available public sources.

---

## Folder Structure

```
Music/
├── Library/
│   ├── Bad Bunny/
│   │   └── Yonaguni/
│   │       └── 01 - Yonaguni.mp3
│   └── Muse/
│       └── Black Holes and Revelations/
│           ├── 01 - Take a Bow.mp3
│           └── 02 - Starlight.mp3
├── Playlists/
│   ├── Mix.json
│   └── Weekly.json
└── Manifest/
    └── library.json
```

Project files:

```
brainzpod_gui.py     unified GUI (Download, Playlists, Library, Tools, Settings, Activity)
BrainzPod.bat        Windows launcher
sync.py              CLI engine (downloads, playlists, lyrics, iTunes import)
library_manager.py   permanent prune engine + CLI
config.json          local settings (gitignored)
```

Every recording exists exactly once under `Library/`. Playlists are JSON lists of
library keys in `Playlists/`, and `Manifest/library.json` maps each key to its
file, metadata, and iTunes track id. Downloading the same song from a playlist, a
single, and an album therefore never creates a second copy or a second iTunes
entry.

---

## Installation

### Requirements

- **Python** 3.10+
- **PyQt6** (desktop interface)
- **FFmpeg** (for stream downloading and transcoding)
- **yt-dlp** (YouTube fallback downloader)

### FFmpeg

#### Windows
1. Download from [ffmpeg.org](https://ffmpeg.org/download.html)
2. Extract the archive and add the `bin` folder to your system `PATH`
3. Verify:
   ```bash
   ffmpeg -version
   ```

#### macOS
```bash
brew install ffmpeg
```

#### Linux
```bash
sudo apt install ffmpeg     # Debian/Ubuntu
sudo dnf install ffmpeg     # Fedora
```

### yt-dlp

```bash
pip install yt-dlp
```

### Python Dependencies

```bash
pip install PyQt6 yt-dlp requests mutagen pyDes
```

> `pyDes` is included locally (`pyDes.py`) but can also be installed via pip. It is used to natively decrypt JioSaavn media URLs.

---

## Configuration

Create a `config.json` in the project root:

```json
{
  "lastfm_user": "YOUR_LASTFM_USERNAME",
  "listenbrainz_user": "YOUR_LISTENBRAINZ_USERNAME",
  "music_dir": "./Music",
  "playlist_limit": 20,
  "embed_lyrics": true,
  "verify_downloads": true,
  "prefer_explicit": true,
  "bad_words": [
    "slowed",
    "reverb",
    "sped up",
    "live",
    "concert",
    "8d",
    "bass boosted",
    "edit",
    "b-side",
    "b side",
    "instrumental",
    "karaoke"
  ]
}
```

| Key                  | Description                                                    |
| -------------------- | -------------------------------------------------------------- |
| `lastfm_user`        | Your Last.fm username (no Last.fm API key or Pro required)     |
| `listenbrainz_user`  | Your ListenBrainz username (used for weekly stats & custom lists) |
| `lastfm_api_key`     | *(Optional)* Last.fm API key (only used if you have Last.fm Pro for weekly charts) |
| `music_dir`          | Directory where downloaded music will be saved                 |
| `playlist_limit`     | Default number of tracks per generated playlist (e.g. 20, 50, 100) |
| `embed_lyrics`       | *(Optional)* Fetch and embed synced LRC when LRCLIB has it, plain lyrics otherwise (`true` by default) |
| `verify_downloads`   | *(Optional)* Shazam-fingerprint each new download and reject a confident mismatch (`true` by default) |
| `prefer_explicit`    | *(Optional)* Prefer JioSaavn's explicit release when both explicit and clean exist (`true` by default) |
| `spotify_client_id`  | *(Optional)* Spotify app client id — improves metadata/artwork coverage |
| `spotify_client_secret` | *(Optional)* Spotify app secret |
| `auto_import_itunes` | *(Optional)* Run the iTunes importer after every download (`true` by default; Windows) |
| `skip_ipod_tracks`  | *(Optional)* Skip playlist tracks already on the connected iPod so dragging never duplicates them (`true` by default) |
| `playlist_include_existing` | *(Optional)* Reuse existing local library tracks in regenerated playlists instead of skipping them (`true` by default; set `false` for new-only lists when dragging manually) |
| `bad_words`          | Keywords that filter out unwanted remixes, bootlegs, B-sides, instrumentals and karaoke from search results |

The `bad_words` list is case-insensitive and filters both JioSaavn and YouTube results.

### Synced lyrics & download hardening

- LRCLIB's `syncedLyrics` is embedded unchanged when it contains at least two `[mm:ss.xx]` timestamps; otherwise plain lyrics are used (LRCLIB plain, then lyrics.ovh). Instrumental tracks get no lyrics.
- Files that already contain lyrics are skipped during normal downloads. Upgrade the whole library, or one track:
  ```powershell
  python sync.py --refresh-all-lyrics --dry-run --limit 25
  python sync.py --refresh-all-lyrics
  python sync.py --refresh-lyrics "Reptilia"
  ```
  The bulk pass is synced-only: it never downgrades an existing synced tag to plain.
- New downloads are checked with Shazam (`verify_downloads`) to catch a source that serves the wrong recording; set `"verify_downloads": false` if a regional/translated title is falsely rejected.
- Leading silence (≥1 s, starting at 0) is detected with ffmpeg and trimmed, and the library duration is updated. This prevents a constant lyric offset on sources with a silent lead-in.
- Tracks are fetched in parallel (default **3 at a time**), and Spotify/JioSaavn/Last.fm metadata lookups for a track overlap. Set `"download_workers"` in `config.json`, the Settings → Behaviour stepper, or pass `sync.py ... --workers N` (1–8; `1` restores sequential downloads).

---

## GUI

One PyQt6 window covers everything:

```powershell
python brainzpod_gui.py
```

or double-click `BrainzPod.bat`.

| Page | What it does |
|---|---|
| **Download** | Single song or album; optional lyrics embedding |
| **Playlists** | Multi-select Last.fm stations, import several playlist links (YouTube, Spotify, Apple Music, JioSaavn, Last.fm), artist radio, lyrics refresh |
| **Library** | Tick albums/playlists to delete, preview, iTunes cleanup |
| **Tools** | Import to iTunes, migrate library, migrate dry-run, watch folder |
| **Settings** | Safe config fields (no secrets shown); restart required after changing `music_dir` |
| **Activity** | Live colourised output from the running command, with Cancel |

Commands run as background `sync.py` subprocesses; only one runs at a time. The interface follows the system light/dark appearance, with rounded cards, native placeholder search fields, animated switches, and a colourised console.

Playlist stations and links are multi-select: tick several stations and one command syncs them all; paste several links and each becomes its own playlist.

---

## Usage

### Generate & Sync Last.fm Playlists

Run the script without arguments to open the interactive playlist generator menu (reads Last.fm's public station JSON directly — **no Last.fm API key or Pro subscription needed**):

```bash
py sync.py
```

You'll be presented with a menu of playlists to generate from your Last.fm data:

```
                          Last.fm Playlist Generator                           
┌──────┬────────────────────────┬─────────────────────────────────────────────┐
│  #   │ Playlist               │ Description                                 │
├──────┼────────────────────────┼─────────────────────────────────────────────┤
│ [1]  │ Recommendations        │ Personalized discoveries from Last.fm       │
│      │                        │ station JSON                                │
│ [2]  │ Mix (Weekly Jams)      │ Blend of your favorites + new               │
│      │                        │ recommendations                             │
│ [3]  │ Neighbours             │ Taste-match: tracks from similar listeners  │
│ [4]  │ Library Rotation       │ Personal rotation from your Last.fm library │
│ [5]  │ Obsessions             │ Tracks you've set as Obsessions on Last.fm  │
│ [6]  │ Weekly Chart           │ Weekly top tracks (ListenBrainz stats /     │
│      │                        │ Last.fm Pro)                                │
│ [7]  │ Artist Radio           │ Similar tracks radio for any artist         │
│      │                        │ (Last.fm JSON)                              │
│ [8]  │ ListenBrainz Playlists │ Sync playlists created for your user        │
└──────┴────────────────────────┴─────────────────────────────────────────────┘

Select playlist(s) (e.g. 1, 3 | 'all' | 'limit 50' | 'q' to quit):
```

- Type a single number (e.g. `1`) or multiple numbers separated by commas (e.g. `1, 3`).
- Type `all` to generate all user Last.fm playlists.
- Type `limit <N>` (e.g. `limit 50`) right in the menu to update the track count on the fly.
- You can also set track limit via CLI (`--limit 50`) or permanently in `config.json` (`"playlist_limit": 50`).
- Unattended CLI flags are also supported: `--recommendations`, `--mix`, `--neighbours`, `--library`, `--obsessions`, `--weekly`, `--artist "The Marías"`, `--no-lyrics`. Flags combine: `py sync.py --mix --neighbours --limit 30` syncs both stations in one run.

Playlists are rebuilt as manifests on every sync; files are reused from `Library/`, so a track shared by several playlists is downloaded and imported once.

---

### Download a Single Song

```bash
py sync.py song "Joji Yeah Right"
```

To specify the artist explicitly, use `Artist - Title` format:

```bash
py sync.py song "Joji - Slow Dancing in the Dark"
```

The file is saved to `Music/Singles/`.

---

### Download an Album

```bash
py sync.py album "Qala"
```

The album is looked up on Spotify first (full tracklist), falling back to the iTunes API. Tracks are sorted by disc and track number, tagged (`TRCK`/`TPOS`), and saved in `Library/` with zero-padded filenames (`01 - Track.mp3`, or `1-01 - Track.mp3` for multi-disc albums). Re-running `album` reuses existing files and backfills missing metadata/lyrics without re-downloading. Works with:
- Movie soundtracks
- Anime OSTs
- Compilations
- Bollywood albums
- Game soundtracks

---

### Library Manager

The **Library** page is the easiest way. It lists albums with checkboxes, playlists with multi-select, and a live preview. **Tick the albums or playlists you want to delete**; everything you leave unticked is kept. There is no archive: deletion is permanent.

Deleting every album is allowed. The app then shows a second, explicit **Delete Everything** confirmation, leaves an empty manifest, and new downloads repopulate the library. The CLI still refuses an empty keep-set by default.

Deleted tracks are removed from any kept playlist, so a playlist can end up with fewer tracks.

CLI equivalent:

```powershell
python library_manager.py --list
python library_manager.py --dry-run --keep-album "Muse|Black Holes and Revelations" --keep-playlist "16x2=8"
python library_manager.py --prune --itunes --keep-album "Muse|Black Holes and Revelations" --keep-playlist "16x2=8"
```

- `--keep-album "Artist|Album"` keeps every track on that album. Album-only (`"Album"`) also works.
- `--keep-playlist "Name"` keeps every track referenced by that playlist.
- `--itunes` runs the existing iTunes importer after deleting; it removes entries whose files are gone and re-adds the kept library.
- The dry run shows kept/deleted counts and the first files without touching anything.

### Import a Playlist from URL

```bash
py sync.py playlist <url>
py sync.py playlist --playlist-url <url> --playlist-url <url>
```

Downloads all tracks from an external playlist. Supported sources are detected automatically, and several links can be imported in one run (each becomes its own playlist).

---

## Supported Playlist Sources

| Source           | URL Format Example                                         |
| ---------------- | ---------------------------------------------------------- |
| **Last.fm**      | `https://www.last.fm/player/station/user/...` or artist URL |
| **ListenBrainz** | Fetched automatically for your configured user             |
| **YouTube**      | `https://youtube.com/playlist?list=...`                    |
| **Apple Music**  | `https://music.apple.com/.../playlist/...`                 |
| **Spotify**      | `https://open.spotify.com/playlist/...`                    |
| **JioSaavn**     | `https://www.jiosaavn.com/playlist/...`                    |

---

## How It Works

```
Last.fm / ListenBrainz / CLI Input
        ↓
Metadata Enrichment (Spotify → JioSaavn → Last.fm → iTunes)
        ↓
Primary Source: JioSaavn Search (Strict Artist + Title + Duration Matching)
        ↓
Fallback Source: yt-dlp (YouTube Search)
        ↓
Album Art & ID3/MP4 Metadata Embedding (mutagen)
        ↓
Canonical Library + playlist manifests
        ↓
iTunes COM import (add missing, dedupe) → iPod sync
```

Metadata and cover art are fetched from:
- Spotify Web API (primary)
- JioSaavn (verified match + regional metadata)
- Last.fm (genre and last-resort artwork)
- Apple Music / iTunes (final fallback)

JioSaavn and YouTube remain the audio delivery systems.

### Download Priority

1. **JioSaavn** — 320kbps `.mp4` streams, decrypted and transcoded to `.mp3` via FFmpeg (verifies artist, title, and track duration to eliminate mismatched songs).
2. **yt-dlp (YouTube)** — Fallback if JioSaavn has no matching track by the requested artist.

---

## Why BrainzPod Exists

Streaming services solved convenience.
They also quietly deleted:
- ownership
- permanence
- intentional listening
- weird little MP3 rituals

BrainzPod is for people who still enjoy:
- offline libraries
- curated playlists
- retro music players
- open music ecosystems
- syncing music like it's 2007 but with modern metadata sorcery

---

## Canonical Library & iTunes

One-time migration after upgrading (moves the old per-playlist folders into
`Library/`, writes playlist manifests, and deletes duplicate files):

```bash
py sync.py migrate --dry-run   # preview
py sync.py migrate             # apply
```

Keep iTunes in sync (idempotent — safe to run any number of times):

```bash
py sync.py import              # add missing tracks, build All Music + playlists, merge duplicates
py sync.py import --dry-run    # report only
```

Automation:
- Every `song`, `album`, and playlist run automatically imports and dedupes when it finishes. Disable per run with `--no-import`.
- Run `py sync.py watch` at login (Windows Task Scheduler) to adopt files dropped into `Music/` and dedupe every 5 minutes (default `--interval 300`).

Deleting a file from `Library/` and running `py sync.py import` (or letting
`watch` run) removes the matching iTunes entry and its playlist references —
including when iTunes copied the file into its own media folder. Re-adding the
file and running `migrate` + `import` restores it.

iPod (automatic sync, files kept on PC): in iTunes, choose **Sync only selected
playlists** and tick `All Music` plus the generated playlists. A duplicate that
still sneaks into iTunes is therefore never synced to the device, and the next
`import` removes it.

### Manual iPod mode (songs stay on the iPod, files deleted from the PC)

Use this for an iPod Touch or any iPod where songs should remain on the device
after the local files are gone. Stock iTunes sync is a mirror, so the device
must be switched to manual management first.

1. In iTunes → device → tick **Manually manage music and videos**. iTunes then
   never removes anything from the iPod on its own.
2. Weekly: run the playlist sync as usual. Tracks already in the local Library
   (including album tracks) are **reused without downloading again** and stay
   in the playlist, so the playlist stays complete. Only tracks whose local
   files were pruned (or that are on the iPod with no local file) are skipped.
   The previous playlist in iTunes is deleted and recreated with the new list.
3. Drag the new playlist onto the iPod in iTunes. Delete the old playlist on
   the iPod in the Music app if you don't want it anymore - removing a playlist
   does not remove its songs from the iPod.
4. Delete the local files you no longer need with the **Library** page (or
   `library_manager.py`). The `delivered` history survives pruning, so future
   playlists will not re-download or re-add those songs.

Manual drags never dedupe against the device: dragging a playlist that contains
songs already on the iPod copies those songs again. For manual drags set
`"playlist_include_existing": false` (new-only playlists) or use automatic
iTunes sync. Only drag playlists made by a fresh sync, and do not drag the
existing `All Music`/weekly playlists after an "entire library" sync. If
duplicates ever appear, run:

```bash
py sync.py device          # report duplicate playlists/songs on the iPod
py sync.py device --fix    # clean duplicate iTunes playlists and trigger an iPod sync
```

The same action is on the GUI's **Tools -> Clean iPod** button. Deleting a
playlist never deletes its songs; duplicate device playlists are removed when
iTunes syncs the cleaned library. Duplicate songs are removed only after their
playlists are pointed at the kept copy.

Limitation: a new playlist includes every track that still exists in the local
Library (existing + new). Once a track is pruned from the PC it stays on the
iPod but is no longer included in PC-built playlists. Previously delivered
songs with no local file are not re-listed; add them on the iPod directly if
you want them there too.

The importer uses the Windows iTunes COM interface and needs `pywin32`
(already listed in `requirements.txt` for Windows).

---

## Troubleshooting

| Issue                          | Likely Fix                                                    |
| ------------------------------ | ------------------------------------------------------------- |
| `ffmpeg` not found             | Install FFmpeg and add it to your system `PATH`               |
| `yt-dlp` not found             | `pip install yt-dlp`                                          |
| ImportError: pyDes             | `pip install pyDes` (or ensure `pyDes.py` is in the root)     |
| No playlists found             | Check your ListenBrainz username in `config.json`             |
| JioSaavn download fails        | The script falls back to yt-dlp automatically                |
| Metadata missing               | iTunes API may not have the track; check your internet connection |
| "Failed to fetch tracks"       | The playlist ID may be invalid or private                     |

If downloads consistently fail from JioSaavn, the API endpoints may have changed. Check for project updates.

---

## Disclaimer

BrainzPod does not host or distribute music.

It acts as an automated search tool that retrieves publicly accessible media. Users are responsible for complying with local laws and platform terms of service.

---

## Credits

Powered by logic and structures originally inspired by:
- [ListenBrainz](https://listenbrainz.org/)
- [MusicBrainz](https://musicbrainz.org/)
- [yt-dlp](https://github.com/yt-dlp/yt-dlp)
- [FFmpeg](https://ffmpeg.org/)
- [Mutagen](https://mutagen.readthedocs.io/)
- JioSaavn integration inspired by [Saavn-Downloader](https://github.com/inovachrono/Saavn-Downloader)

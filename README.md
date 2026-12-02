<p align="center">
  <img src="assets/banner.png" alt="Retake" width="100%">
</p>

<p align="center">
  <b>Turn a VCT broadcast VOD into a 2D tactical replay, round by round, synced with the video.</b><br>
  Desktop app for Valorant match review. Windows and macOS. <a href="README.fr.md">Version française</a>
</p>

<p align="center">
  <img src="assets/demo.gif" alt="2D replay synced with the broadcast" width="100%">
</p>

## Why Retake

Pro Valorant matches are the best material to learn from, but they are hard to study:

- **The Riot API does not expose tournament matches**, so stats sites cannot show them.
- **2D replay tools read the game's own replay files**, which only exist for matches you played yourself.
- **The broadcast VOD is the only source** for VCT games, and scrubbing a 3-hour video to see who went where is slow.

Retake works from that video alone. It watches the broadcast like an analyst would: it reads the score bar, the side panels and the minimap, and turns them into a clean top-down replay of every round, next to the original footage. It is made for coaches, analysts and players who review pro play.

Everything runs on your computer. No account, and nothing is uploaded: the only network traffic is the VOD download and the map and agent images.

## What it does

Drop a VOD file or paste a YouTube / Twitch link. The app reads the broadcast itself (no Riot API, no replay file) and builds:

- **A 2D replay of every round**: each player's agent and name on a clean map, smooth movement, 3-second trails, death markers, current callout.
- **Round segmentation**: score, winner and duration of each round, a timeline of the whole map, keyboard navigation.
- **Big fights flagged**: sequences of 3+ eliminations, one click to watch them in the video.
- **BO3 / BO5 support**: one VOD, one entry; every map is detected, split and analysed on its own, with the series score.
- **Annotations**: pen, arrows and text on the map, saved per round.
- **A library**: folders to organise your reviews, match info read from the video title.

<p align="center">
  <img src="assets/screenshot-replay.png" alt="Replay screen" width="49%">
  <img src="assets/screenshot-library.png" alt="Library with a BO5 split into maps" width="49%">
</p>

## Download

- **Windows 10/11**: get `Retake-Setup-<version>.exe` from [Releases](../../releases). No admin rights needed. The installer is not code-signed yet, so SmartScreen may ask you to confirm ("More info" then "Run anyway").
- **macOS (Apple Silicon)**: run from source, see below.

Your reviews are stored in `%LOCALAPPDATA%\Retake` on Windows (kept across updates).

## How it works

The visuals below come from a real analysis: Karmine Corp vs Team Liquid, VCT EMEA Finals in Barcelona, map 2 (Ascent), round 1. Every step shows what the broadcast displays and what Retake reads from it.

### 1. Find the maps

![Find the maps](assets/how-1-maps.png)

The app looks at one frame every 20 seconds. A new map starts when the `CURRENT:` map name in the top bar changes, or when the round number drops (18 back to 2). A full BO5 becomes one entry with its maps, each analysed on its own.

### 2. Read the HUD

![Read the HUD](assets/how-2-hud.png)

The video is then read at 2 frames per second by 8 processes in parallel. Round number, score and timer are read by OCR (Apple Vision on macOS, RapidOCR on Windows). Health is measured from the exact team colours of each bar, not by reading the numbers.

### 3. Who is who

![Who is who](assets/how-3-agents.png)

Each player's agent is recognised from the side-panel portrait, using the official icons. Player names and team tags are read on 9 frames per map and voted, so one bad read does not matter. In a series, team sides are decided across all maps, because teams swap sides between maps.

### 4. Where they are

![Where they are](assets/how-4-positions.png)

Every agent icon is template-matched on the minimap, tracked frame to frame (teleports included) and cleaned. The broadcast minimap is then calibrated on the official map image (rotation, scale and offset found automatically), so each position lands on the clean map with the name of its callout.

### 5. Rounds and kills

![Rounds and kills](assets/how-5-rounds.png)

Rounds are cut on the round counter, and the winner comes from the score. A death is a health bar that stays empty. Three or more deaths less than 6 seconds apart become a big fight, listed in the replay with a link to that moment of the video.

A 42-minute map takes about 5 minutes on an Apple M4 (a full 3-hour BO5: 24 minutes). Re-opening or rebuilding an analysis takes seconds.

## Architecture

Retake is a single Python process. A small HTTP server bound to `127.0.0.1` serves the pages, the videos and a JSON API; a native window (pywebview) displays those pages. The same pages work in a regular browser with `python app.py --serveur`.

### Overview

```mermaid
flowchart LR
    user(["You: drop a VOD<br/>or paste a link"]) --> win["Desktop window<br/>pywebview"]

    subgraph server["app.py: local server"]
        static["Pages + video<br/>HTTP Range"]
        api["JSON API"]
    end

    win -- "pages" --> static
    win -- "actions" --> api
    api --> queue["Job queue<br/>1 worker thread"]
    queue -- "link" --> dl["yt-dlp"]
    queue -- "video" --> pipe["analyse_vod.py<br/>8 processes"]
    pipe --> cv["spike/<br/>computer vision"]
    yt["YouTube / Twitch"] --> dl
    vapi["valorant-api.com<br/>maps + agent icons"] --> pipe
    dl --> disk[("Data folder<br/>vods/, analyses/, cache/")]
    pipe -- "data.json + map.png" --> disk
    static -- "reads" --> disk
```

### Analysis pipeline

`analyse_vod.run()` turns one video into one replay per map. The two expensive passes over the video are cached, so changing the round or kill logic and rebuilding an analysis takes seconds.

```mermaid
flowchart TD
    vod["VOD file (mp4)"] --> find["find_maps<br/>1 frame every 20 s: round number + CURRENT: map name"]
    find --> agents["Per map, on a frame with 10 players alive<br/>panel_agents + icon_sizes: who plays which agent"]
    agents -. cache .-> mapsjson[("maps.json")]
    agents --> read["read_video: 2 fps, 8 processes<br/>sample: round, score, timer, health, minimap candidates"]
    read -. cache .-> lecture[("lecture.json")]
    read --> names["panels + orient_teams<br/>names and team tags voted on 9 frames"]
    names --> build

    subgraph build["build_replay, once per map"]
        direction LR
        rounds["segment_rounds<br/>rounds, score, winner"]
        deaths["find_deaths + find_sequences<br/>kills, big fights"]
        track["track + stabilize<br/>one path per player"]
        calib["plan2d.calibrate<br/>minimap to clean map"]
    end

    build --> out[("maps/N/data.json<br/>map.png, agents/")]
```

### Modules

| File | Role | Main entry points |
|---|---|---|
| `app.py` | Desktop app: pywebview window, local HTTP server (static files, video with Range requests, JSON API), job queue, yt-dlp downloads, match info from the video title | `main`, `Handler`, `worker`, `download`, `parse_title` |
| `analyse_vod.py` | The pipeline, from a VOD to replay files; parallel video reading and caches | `run`, `find_maps`, `read_video`, `sample`, `build_replay` |
| `spike/hud.py` | Reads the overlay: round, score, timer, map name, health bars. OCR by Apple Vision on macOS, RapidOCR elsewhere | `read_round`, `read_score`, `health`, `ocr` |
| `spike/agents.py` | Agent recognition from the side panels, icon matching on the minimap, tracking | `panel_agents`, `candidates`, `track`, `stabilize` |
| `spike/minimap.py` | Minimap position in the overlay, team colour of an icon ring | `MINIMAP`, `ring_team`, `detect` |
| `spike/plan2d.py` | Calibrates the broadcast minimap on the clean map, projects positions, finds callouts | `calibrate`, `frame_to_clean`, `callouts_px` |
| `index.html` | Library: drop zone, progress, folders, series | |
| `viewer/index.html` | Replay: video, 2D map on a canvas, round timeline, big fights, annotations | |
| `theme.css` | Shared dark theme | |
| `make_app.sh`, `make_icon.py` | macOS app bundle and icons | |
| `windows/installer.iss`, `.github/workflows/windows.yml` | Windows installer and CI | |

The `spike/` folder started as the feasibility study of the project (results in [spike/RESULTATS.md](spike/RESULTATS.md), in French) and became the computer vision layer of the app.

### Data on disk

```text
<data folder>              project folder from source, %LOCALAPPDATA%\Retake on Windows
├── vods/                  downloaded videos, or links to the files you dropped
├── cache/                 valorant-api maps and agent icons
├── dossiers.json          library folders
└── analyses/<id>/         one entry per VOD
    ├── meta.json          source, title, teams, status, series score, folder
    ├── maps.json          cache: map boundaries, agents, icon sizes
    ├── lecture.json       cache: everything read on each frame (2 per second)
    └── maps/<n>/          one replay per map
        ├── data.json      rounds, deaths, big fights, positions, callouts
        ├── map.png        clean map, rotated like the broadcast minimap
        ├── agents/        icons shown on the 2D map
        └── annotations.json
```

### Local API

| Route | Method | Use |
|---|---|---|
| `/api/jobs` | GET | Library and progress of running analyses |
| `/api/analyse` | POST | Start from a link or a file path |
| `/api/upload` | POST | Video sent from a browser (`--serveur` mode) |
| `/api/relancer` | POST | Retry a failed analysis (downloads resume) |
| `/api/supprimer` | POST | Delete an analysis |
| `/api/dossiers`, `/api/classer` | GET, POST | Folders, and moving an analysis into one |
| `/api/annotations` | POST | Save the drawings of a round |

The server only listens on `127.0.0.1`, and POST requests coming from another web page are refused.

### Build and release

```mermaid
flowchart LR
    src["Source<br/>app.py, analyse_vod.py, spike/, pages"]
    src -- "push or tag v*" --> gha["GitHub Actions<br/>windows-latest"]
    gha --> t1["selftest<br/>on the source"]
    t1 --> pyi["PyInstaller<br/>+ ffmpeg LGPL + Deno"]
    pyi --> t2["selftest<br/>on the .exe"]
    t2 --> inno["Inno Setup"]
    inno --> rel["GitHub Release<br/>installer + portable zip"]
    src -- "sh make_app.sh" --> mac["Retake.app<br/>runs the source in .venv"]
```

### Design choices

- **Broadcast only.** No Riot API key and no replay file: the VOD is the only thing every pro match has.
- **Read once, rebuild often.** `maps.json` and `lecture.json` keep everything read from the video, the replay is rebuilt from them.
- **Parallel without filling the memory.** ffmpeg decodes while 8 processes analyse, with at most 64 frames waiting, and only the 4 useful regions of each frame are sent to the workers.
- **Native OCR when there is one.** Apple Vision on macOS reads the score font reliably; RapidOCR (ONNX) is bundled for Windows.
- **Video that seeks instantly.** The server answers HTTP Range requests, and downloads are forced to H.264 so the native window can play them.

## Accuracy and limits

Tested on VCT 2025-2026 broadcasts (Champions Paris, EMEA Kickoff, a full EMEA BO5).

- Rounds and scores: all 82 rounds of a full BO5 found, final scores and series score correct, team sides and all 10 player names right on every map.
- Positions: about 6 to 7 of the ~8.6 alive players are placed on average during play; low-contrast or stacked icons (Astra, players on top of each other) are the usual misses.
- Kills: read from the health bars. When the broadcast switches to its end-of-round "clutch" layout, the last kills of the round are not counted yet.
- Built for the VCT broadcast layout: other tournaments or older overlays need new HUD coordinates.
- Windows build: same pipeline with RapidOCR; speed depends on your CPU.

## Run from source

Requires Python 3.12+ and ffmpeg (plus Deno or Node for YouTube downloads).

```bash
# macOS
brew install ffmpeg node
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sh make_app.sh            # builds "Retake.app"
```

```powershell
# Windows (ffmpeg and deno on PATH)
py -3.12 -m venv .venv; .venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py
```

`python app.py --serveur` serves the app on http://127.0.0.1:8765 without the desktop window. `python app.py --selftest` runs the checks.

The Windows installer is built by GitHub Actions ([windows.yml](.github/workflows/windows.yml)): PyInstaller, bundled ffmpeg (LGPL build) and Deno, Inno Setup. Push a `v*` tag to publish a release.

## License

[MIT](LICENSE). Bundled tools keep their own licenses (ffmpeg LGPL build, yt-dlp, RapidOCR).

## Legal

Retake was created under Riot Games' "Legal Jibber Jabber" policy using assets owned by Riot Games. Riot Games does not endorse or sponsor this project.

Map and agent images come from [valorant-api.com](https://valorant-api.com). Broadcast VODs belong to their owners: the app analyses a video you provide and does not redistribute it.

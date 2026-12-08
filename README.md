# Kindle Desk Hub (PW3 5.16.2.1.1 Wireless Display + Studio)

Turn a **Kindle Paperwhite 3 (7th Gen, 1072 x 1448, 300 PPI)** running firmware `5.16.2.1.1` into a wireless e-ink desk display, real-time Spotify lyrics screen, leaderboard showcase, wireless PNG/PDF frame host, and KOReader OPDS library.

## Features

1. **Real-Time Spotify Lyrics (`spotify` mode)**
   - Polls live playback using your Spotify OAuth token (automatic refresh token flow or pasted access token).
   - Fetches synced line-by-line timestamps using your optional `sp_dc` cookie, with automatic **LRCLIB** fallback (`lrclib.net`) and local disk caching.
   - Uses partial-friendly delta hashing so the Kindle only redraws when the active lyric line changes, minimizing e-ink ghosting.
   - Includes a built-in **Demo Preview** toggle for instant testing.

2. **Leaderboard Showcase (`leaderboard` mode)**
   - Supports **Custom Local JSON** rows, **Live GitHub Stars** search queries, or any **External HTTP JSON** feed.

3. **Hosted PNG & Image Drop (`png` mode)**
   - Drag and drop PNG, JPG, WebP, BMP, or GIF images into the Studio UI.
   - Auto-scales (`contain` or `cover`), applies optional 16-shade Floyd-Steinberg e-ink dithering, and supports timed slideshows.

4. **PC PDF Streamer & KOReader Wireless OPDS (`pdf` mode + `/opds`)**
   - Stream any PDF from your PC page-by-page wirelessly as 300 PPI grayscale frames with adjustable contrast.
   - Exposes `/opds` and `/files/pdfs/{filename}` so **KOReader** on your Kindle can browse and download full PDFs over Wi-Fi.

5. **Two-Way Wireless Architecture**
   - **Kindle Pull Mode (PC Port `8787`):** `desk_hub_pull.sh` polls `/api/kindle/meta.txt` and fetches `/api/kindle/frame.png` only on content changes.
   - **Kindle Direct Push Mode (Kindle Open Port `8080`):** `desk_hub_push_receiver.lua` runs via KOReader's bundled `luajit` + `luasocket`, opening TCP `8080` on the Kindle so the PC Studio can push PNGs (`POST /display`) and frontlight brightness (`POST /brightness?level=0..24`) directly.

## Quick Start

1. Follow [`JAILBREAK_AND_SETUP_GUIDE.md`](./JAILBREAK_AND_SETUP_GUIDE.md) to copy `kindle_staging/1_COPY_TO_KINDLE_FOR_WINTERBREAK` and `kindle_staging/2_COPY_TO_KINDLE_AFTER_JAILBREAK` onto your Kindle.
2. Copy `.env.example` to `.env` if setting credentials manually (note: `.env` and `data/` are gitignored).
3. Launch the PC server and Studio UI:
   ```powershell
   $env:PYTHONPATH = "E:\kindle-desk-hub\src"
   python -m kindle_desk_hub.app
   ```
   Or double-click `Start_Kindle_Desk_Hub.bat`.
4. Open `http://127.0.0.1:8787` in your browser.

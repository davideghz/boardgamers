# Tutorial videos and channel graphics

What Board Gamers publishes on its YouTube channel, generated from code with
[Playwright](https://playwright.dev):

- `videos/`: the tutorials, recorded on the local dev server with the demo data, signed in as a demo
  persona. They change together with the interface: a renamed button or URL breaks the recording.
- `banner/`: the channel banner, an HTML page rendered to PNG.

Everything goes to `out/`, which is not versioned: videos and images are generated, and the published
ones live on YouTube.

## Setup

Node 18+ and, for the MP4, `ffmpeg` (`brew install ffmpeg`). From this folder:

```bash
npm install
npm run setup   # downloads Playwright's Chromium
```

The videos also need the demo data (`python manage.py seed_ui_personas`) and the dev server on
`http://localhost:8000` (DEBUG, for `/dev/personas/`).

## Video «Come creare una manifestazione»

`videos/festival.mjs` signs in as `demo_gestore`, creates the festival «Natale in Gioco» from the «Crea»
menu, adds its dates, links «Giornata Demo con ludoteca», publishes it and ends on its public page, with a
visible cursor and captions. It creates the festival for real, so delete the previous one first:

```bash
python manage.py shell < tools/media/videos/cleanup.py   # from the project root
npm run festival                                          # from tools/media
```

Output: `out/festival.webm` and, with ffmpeg, `out/festival.mp4` (1080p). Captions, timings and the
festival's data are in the script. A new tutorial is a new script in `videos/` on the same helpers
(`click`, `clickNav`, `type`, `caption`).

## YouTube banner

`banner/banner.html` is the channel banner (2560x1440); everything that must be readable stays in the
central 1546x423 area YouTube shows on every device.

```bash
npm run banner
```

Output: `out/youtube-banner.png` to upload, `out/youtube-banner-guide.png` with that area outlined.

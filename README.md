# Reddit Scouter

A local Python server and web interface for inspecting a Reddit user's public post and comment history across Reddit and public Reddit archives.

## Features

- **Multi-source history lookup:** Checks Reddit's API (with optional OAuth API keys or unauthenticated fallback) alongside **Arctic Shift** and **PullPush** archives, merging and deduplicating results.
- **Deleted & removed recovery:** Restores removed post/comment text when archived before deletion and flags items missing from Reddit's live listing (requires Reddit API access to compare live vs. archived history).
- **Streaming loader:** Loads the newest batch first, then continues up to 500 items with controls to load a custom amount, load everything or stop mid-run.
- **Five views:** Profile summary & external archive links (Undelete PullPush, PullPush Search, ihsoyct, Arctic Shift, Reveddit, Wayback Machine), interactive **Star chart** timeline, searchable/filterable **History**, **Subreddits** breakdown and **Top 60 words**.
- **Export:** Download filtered results as UTF-8 CSV (with Excel formula-injection protection) or JSON.
- **Waiting mini-game & Easter egg:** Includes *Lickety swing* for slow archive lookups and a blood-moon legacy mode (click the moon five times). Legacy mode shows only missing, removed and recovered items including `[deleted]`/`[removed]` stubs and highlights them on the chart.

## Requirements

- **Python 3** (standard library only, nothing to `pip install`)
- A modern web browser
- An internet connection
- *(Optional)* Approved Reddit API `client_id` and `client_secret` for direct Reddit lookups

*(Note: The Star chart uses Chart.js and the page uses the Reddit Sans font. Both load from public CDNs.)*

## Quick Start

```bash
git clone https://github.com/BB33REDDIT/Reddit-Scouter.git
cd Reddit-Scouter
python server.py
```

Open **http://localhost:8000** in your browser and enter a Reddit username.

## Running Tests

```bash
python -m unittest test_server
```

## Notes & Limitations

- The local server binds to `127.0.0.1:8000` and blocks cross-origin `/api/*` requests from other websites.
- Public archives (Arctic Shift, PullPush) are volunteer-run and can be slow, out of date or temporarily unavailable.
- Saved API keys are stored locally in `config.json` (git-ignored) and are never served by the static file handler.

## License

Code in this repository is licensed under the **Apache License 2.0**. See [LICENSE](LICENSE) for details.

**Third-party assets:** `public/legacy-on.mp4` and `public/legacy-off.mp4` are Chad Cat meme clips (sourced from KLIPY) used for the legacy-mode Easter egg and are **not** covered by the Apache License 2.0 grant.

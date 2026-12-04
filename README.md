# Indian Meme Bot

A fully automated Indian meme page for Instagram. The only human step is approval in Telegram.
Everything runs on free tiers.

## How it works

```
 Cloudflare Worker (free)          GitHub Actions (free, public repo)                 Instagram
 ─────────────────────────         ─────────────────────────────────────────          ─────────
 Telegram button tap  ──instant──▶ read decisions ─▶ do what's due ─▶ save state ─▶  image posts
 every 10 min clock   ──────────▶  • 8 AM batch: 6 memes, 10 content pillars          Reels
                                   • post slots 13:00 / 19:30 / 21:30 IST
                                   • stats at 24h/72h → learn what works
                                   • urgent meme when something huge trends
```

1. **Morning batch (8 AM IST):** the bot reads Google Trends India and Google News (cricket, Bollywood/OTT, viral, tech/money) and makes about 6 memes. It rotates across 10 content pillars (viral trend, cricket, Bollywood/OTT, tech & money, office, college, family, food, regional, festivals/seasons), so the page appeals to every kind of Indian audience. About a third are **Reels** (GIF-style video memes).
2. **Templates:** every shortlist includes at least 5 of the **latest Indian templates** (pulled live from indianmemetemplates.com), plus evergreen desi formats and global formats. Templates used recently are skipped.
3. **You approve in Telegram.** Each meme has four buttons: ✅ Approve · ❌ Reject (a replacement is made) · ✍️ New caption (same template and story, new joke) · ⚡ Post now.
4. **Approved memes join a queue** and post automatically at the time slots. Urgent and news memes go first, evergreen ones fill gaps, and reels alternate with images. News memes that are too old are dropped.
5. **It learns.** 24h and 72h after each post it reads Instagram's stats (reach, likes, comments, shares, saves) and gives more weight to the pillars and formats your followers share and save.
6. **Breaking trends:** if something passes 100K+ searches during the day, you get a ⚡ BREAKING meme to approve fast.

## Telegram commands

Start a private chat with your bot, send `/start`, then use:

| Command | What it does |
|---|---|
| `/more 3` | make 3 more memes now |
| `/queue` | approved memes waiting to post |
| `/status` | today's numbers, queue, best-performing pillars |
| `/batch` | run the daily batch again |
| `/retry <id>` | re-queue a meme whose publishing failed |
| `/pause` / `/resume` | stop / restart generating and posting |

## Setup (all free)

### 1. Repository secrets and variables
**Settings → Secrets and variables → Actions**

Secrets:
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (numeric ID of your private review channel), `TELEGRAM_MODERATOR_USER_ID` (your numeric personal ID)
- `GEMINI_API_KEY`
- `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_USER_ID`
- `GIPHY_API_KEY` *(optional)*: a free beta key from developers.giphy.com. It adds real animated reaction GIFs to Reels. Without it, Reels animate the latest Indian still templates.

Variables: `INSTAGRAM_PUBLISH_ENABLED=true` to actually post; `GEMINI_MODEL` (optional).

Keep the repository **public**: GitHub Actions minutes are free and unlimited only for public repos. GitHub Pages must be enabled (Source: GitHub Actions) so Instagram can fetch the media.

### 2. Cloudflare Worker (instant buttons + on-time schedule)
GitHub's own schedule often runs hours late, so a free Cloudflare Worker (`worker/`) acts as the clock and receives button taps instantly. Until it's connected, the bot still works in a slower fallback mode that polls Telegram.

1. Deploy `worker/src/index.js` to a free Cloudflare account with a KV namespace bound as `INBOX`, the vars `GITHUB_REPO` and `WORKFLOW_FILE=bot.yml`, and a `*/10 * * * *` cron (see `worker/wrangler.toml`; `npx wrangler deploy` works). Put its URL in `config/worker.json`.
2. Create a GitHub **fine-grained token**: Settings → Developer settings → Fine-grained tokens → only the `indian-meme-bot` repo → **Actions: Read and write**. Save it as repository secret `GH_DISPATCH_TOKEN`.
3. **Actions → Connect Cloudflare worker → Run workflow.** GitHub proves who it is with its signed OIDC token, hands the bot secrets to the worker, and points the Telegram webhook at it. No Cloudflare token is ever stored in GitHub.

To go back to polling mode, call Telegram's `deleteWebhook` for your bot.

### 3. Tune it
Edit `config/settings.json`:

| Setting | Default | Meaning |
|---|---|---|
| `watermark` | `""` | your @handle, drawn on every meme |
| `post_slots_ist` | 13:00, 19:30, 21:30 | when queued memes go live |
| `batch_hour_ist` / `batch_size` / `reels_per_batch` | 8 / 6 / 2 | morning batch |
| `pillars` | weights | raise a pillar to see more of it |
| `breaking_min_searches` | 100000 | threshold for ⚡ breaking memes |
| `reel_seconds` | 7 | Reel length (short clips loop to fill it) |

## Free-tier budget

| Service | Use per day | Free limit |
|---|---|---|
| GitHub Actions | ~150 short runs | unlimited for public repos |
| Cloudflare Workers / KV | ~200 requests, ~30 writes | 100k requests/day, 1k writes/day |
| Gemini | ~10–25 requests | check aistudio.google.com/rate-limit |
| GIPHY (optional) | ~10 searches | 100/hour beta key |
| Instagram API | 3–6 posts | 50–100 posts / 24h |

Media older than 14 days is deleted from `generated/` so the Pages site stays small.

## Local test

```bash
pip install -r requirements.txt
python -m unittest discover -s tests
```

## Notes
- Instagram's API doesn't animate GIF files, so all GIF memes are rendered as MP4 Reels (1080×1920).
- Templates and clips are film/TV/viral stills and clips collected by third parties. Neither source grants reuse rights, and Instagram can flag copyrighted clips and audio. Review what you approve.
- Political, religious and vulgar templates are filtered out (`BLOCKED_TEMPLATE_WORDS` in `src/visual_memes.py`), and Gemini is told to avoid those topics.

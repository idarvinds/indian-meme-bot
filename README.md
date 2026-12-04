# Indian Meme Bot

Daily India-trend meme generator with Telegram human approval and Instagram publishing.

## Flow

1. At 9:00 AM IST a tiny workflow kicks **Telegram moderation and Instagram publishing**, which does everything else in one queue.
2. It collects what India is talking about today: Google Trends daily searches for India (with search volume), Google News India (top stories, cricket, Bollywood/OTT, viral, tech/money) and hot posts from Indian meme subreddits (used only for tone and slang).
3. Gemini gets the trend-ranked headlines plus a **random shortlist of 8 templates**. At least 5 of them are the **latest Indian templates**, pulled live from indianmemetemplates.com every run (added in the last 120 days, newest and "Trending" ones weighted highest; political, vulgar, audio and video entries are filtered out). The rest come from evergreen desi formats in `templates/catalog.json` and Imgflip's popular formats. Templates used in the last 12 candidates, and every template rejected today, are left out, so it can't keep picking the same one.
4. It renders the meme with Pillow and sends it to your private Telegram channel with **Approve** and **Reject & regenerate** buttons.
5. The run then **stays online for ~25 minutes, listening to the buttons**. Reject → a new meme (different topic and template) arrives within a minute or two. While a decision is pending, the run re-dispatches itself, so someone is always listening during the day.
6. Approve → the image is saved and published to Instagram.
7. If Gemini or a feed fails, you get a Telegram notice and it retries automatically (up to 4 failures/day, 10 candidates/day).

Use a **public** repository: the listener uses Actions minutes continuously while a meme is waiting for approval, which is free only for public repos.

Optional repository variables: `GEMINI_MODEL`, `INSTAGRAM_PUBLISH_ENABLED=true`, `GENERATE_AFTER_HOUR_IST` (default 9).

## Required GitHub secrets

Add these under **Settings → Secrets and variables → Actions**:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `GEMINI_API_KEY`
- `INSTAGRAM_ACCESS_TOKEN`
- `INSTAGRAM_USER_ID`

`GEMINI_MODEL` defaults to `gemini-2.5-flash`.

## Gemini free tier

The bot normally uses one Gemini request per day. Each rejected candidate uses one or two more requests (one extra if Gemini's first answer breaks a rule). The configured maximum is 10 rejections per day, so worst-case usage is roughly 25 requests daily.

Check your project-specific quota at: https://aistudio.google.com/rate-limit

## Instagram requirements

- Instagram Business or Creator account.
- Long-lived Instagram access token generated through Meta's Instagram API setup.
- `instagram_business_basic` and `instagram_business_content_publish` permissions.
- GitHub Pages enabled so generated images have public HTTPS URLs.

## Local test

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m unittest discover -s tests
# full run (needs secrets in .env): python -m src.moderation run --listen 120
```

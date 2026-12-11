# TubeRadar AI — YouTube Niche Research Telegram Bot

A personal Telegram bot that researches any niche using YouTube Data API v3, Google Trends relative-interest data, optional Gemini analysis, and an optional keyword-volume provider. All report history is stored locally in the built-in SQLite database `youtube_research.db`; no external database service is required.

## What the report means

- **Videos and performance:** YouTube Data API v3 search, video statistics and public channel statistics. YouTube may hide or round subscriber counts.
- **Topics:** Gemini analyzes current YouTube results. Accepted topics must cite retrieved video-title evidence. Without Gemini, topic candidates are derived from retrieved titles.
- **Google Trends:** PyTrends retrieves interest-over-time for 7 days, 30 days, 90 days, and 12 months; related and rising queries; related and rising topics; and a daily trending-search feed for supported countries. Niche research runs these lookups automatically. Rising and related Google queries are also searched on YouTube before Gemini evaluates the evidence.
- **Search interest:** Google Trends indexes are relative Google Search interest scores from 0–100, not searches/month or YouTube search interest. Each topic's 90-day index is normalized within its five-keyword comparison request; scores from separate batches are not directly comparable.
- **Search volume:** YouTube monthly search volume is unavailable from the YouTube Data API, so reports do not invent it. Optional DataForSEO Google Ads estimates are explicitly labeled Google Search estimates, not YouTube volume.
- **Competition:** A heuristic based on YouTube's approximate result count and subscriber data from sampled results. It does not guarantee ranking difficulty.
- **Opportunity score:** Competition ease (25%), Google Trends change (25%), recent views/day (35%), and views/subscribers (15%). Missing components are omitted and the remaining weights are renormalized. This is a research prioritization heuristic, not a ranking or virality guarantee.

The default 20 topics can use approximately 2,100 YouTube quota units (one initial search, one search per topic, plus batched detail lookups). Check your project's current quota and adjust `MAX_TOPICS` within 20–30 as needed. Failed topic lookups are reported as partial results.

## Setup on Windows

1. Use Python 3.12 or newer.
2. Create a Telegram bot with **@BotFather**: send `/newbot`, follow the prompts, and copy its token.
3. In Google Cloud Console, enable **YouTube Data API v3** and create an API key. Restrict it to that API where possible.
4. Create a Gemini API key in Google AI Studio if AI topic grouping and recommendations are desired.
5. (Optional) For Google Ads volume estimates, provide DataForSEO account login and password as `login:password` in `KEYWORD_PROVIDER_API_KEY`. Review its pricing before enabling it.
6. Copy `.env.example` to `.env` and set your credentials. Do not commit `.env`.
7. Install and start the bot:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   python bot.py
   ```

On startup, SQLite creates `youtube_research.db` in the project directory (or at the optional `SQLITE_DB_PATH`). Tables for reports, topics, keywords, and videos are created automatically. The database is local, ignored by Git, and requires no separate installation.

Send a niche directly in Telegram, or use `/research Finance`. `/trending AI` runs the same research pipeline. After a report, buttons can rerun research for a region or video format. For a country not listed, choose **Other country (ISO-2)** and send a two-letter code such as `AU`.

## Commands

- `/start` — welcome and instructions.
- `/help` — usage information.
- `/research <niche>` — research a niche; you can also send a niche directly.
- `/trending <niche>` — research current videos in a niche.
- `/history` — list your recent saved reports.
- `/history <id>` — retrieve a saved report.
- `/history search <query>` — search saved niches, topics, and keywords.
- `/cancel` — cancel active research.

## Environment variables

Required: `TELEGRAM_BOT_TOKEN` and `YOUTUBE_API_KEY`. `GEMINI_API_KEY` enables AI analysis. Google Trends uses PyTrends and requires no API key. `KEYWORD_PROVIDER_API_KEY` is optional and only used for DataForSEO. `SQLITE_DB_PATH` is optional; use it to put the database on a persistent mounted volume. `TELEGRAM_ALLOWED_USER_IDS`, `GEMINI_MODEL`, `RESEARCH_CACHE_HOURS`, and `MAX_TOPICS` are optional existing bot settings.

## Railway deployment

Deploy this project as a single worker using the included `Procfile` / `railway.json`, then add the required API keys in the Railway service's **Variables** page. Railway's container filesystem is not guaranteed to persist across redeploys. To keep history, attach a Railway volume and set `SQLITE_DB_PATH` to a file on its mount path, for example `/data/youtube_research.db`. Keep one bot instance to avoid SQLite multi-instance coordination issues.

## API usage / limitations

Research results are cached in memory for `RESEARCH_CACHE_HOURS`; the cache is process-local, while reports, topic, keyword, and video records plus successful Google Trends responses are saved to SQLite. Trends cache entries expire after one hour. PyTrends requests are serialized and spaced to reduce rate limiting. Google Trends is best-effort and can return rate-limit or network errors; YouTube research continues with a visible data limitation. The worldwide Trends feed does not have a global daily-trending selector, so worldwide related/rising searches are used instead. SQLite connections are opened per operation, use parameterized SQL, and are closed after use. Gemini failures fall back to title-derived topics.

To install/update only the Trends dependency in an existing environment:

```powershell
python -m pip install pytrends
```

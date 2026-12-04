# Digest feed for CoreyMcLaughlin.com

Every night this repo checks the Stansberry Digest sitemap for new issues under
Corey McLaughlin's byline. For each one it makes a thumbnail and publishes an RSS feed at
**https://coreymclaughlin-oss.github.io/digest-feed/feed.xml**.

JournoPortfolio's **Articles → Article Feeds** importer reads that feed and adds the articles to the site.

Nothing here costs money. GitHub Actions and Pages are free for public repos, and the
thumbnails use Cloudflare Workers AI's free daily allowance (roughly 150+ images a day).
Until the Cloudflare keys are added, or if the service fails, a branded title card is used instead.

## Things you might want to change

| What | Where |
|---|---|
| Tags every article gets | `config.json` → `always_tags` |
| Topic tags (tag → words that trigger it) | `topics.json` |
| Most tags per article | `config.json` → `max_tags` |
| Look of the AI images | `config.json` → `image_style` |
| Title-card colors and label | `config.json` → `card_colors`, `card_accent`, `card_label` |
| Skip a specific issue | add its URL slug to `config.json` → `skip_slugs` |
| Run it right now | **Actions** tab → *Update Digest feed* → **Run workflow** |

To replace an image, upload a new file over `docs/images/<slug>.jpg`.

## Cloudflare keys (for AI thumbnails)

1. Sign up free at dash.cloudflare.com, then open **Workers AI** in the menu.
   Copy your **Account ID**.
2. Under **Workers AI**, choose **Use REST API → Create a Workers AI API Token**, and copy the token.
3. In this repo, go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `CF_ACCOUNT_ID`
   - `CF_API_TOKEN`

On the next run, the title cards on recent issues are swapped for AI images.

## JournoPortfolio touch-up (`jp_fix.py`)

JournoPortfolio's feed importer reads the Stansberry page directly. That means it ignores the
feed's image and tags, and it leaves " | Stansberry Research" on the end of the title. So after each import,
`jp_fix.py` logs in to JournoPortfolio and edits every new Digest entry. It sets the clean title and the subtitle
excerpt, adds the **Investing** tag plus topic tags, and uploads the thumbnail. It also adds a missing
Investing tag or removes the title suffix on any other recent Digest entry.

It needs two repository secrets: `JP_EMAIL` and `JP_PASSWORD`. Without them the step is skipped.
The job runs every 6 hours, so new issues are usually fixed within a few hours of the import.

## How it works

`generate.py` does the following:

1. Reads `stansberryresearch.com/stansberry-digest/<year>/sitemap.xml`.
2. Opens each recent issue and checks the byline in the page's structured data.
3. Cleans the title and uses the Digest subtitle as the excerpt.
4. Picks tags: the always-on tags, then topics matched from `topics.json`, then companies cited with a ticker, such as "Nvidia (NVDA)".
5. Makes the thumbnail, then writes `docs/feed.xml`.

It keeps track of finished issues in `data/articles.json`.

# LDOCE Offline

Scrapes the [Longman Dictionary of Contemporary English](https://www.ldoceonline.com)
into a self-contained static site, then packages it into a [ZIM](https://openzim.org)
file for offline reading with [Kiwix](https://www.kiwix.org).

## ⚠️ Disclaimer

The dictionary content (definitions, examples, pronunciations, audio) is
**copyrighted by Pearson / Longman**, not by this project. This repository
contains no dictionary content itself — only the tooling used to build a
personal, offline copy from a copy you access legitimately.

This project is intended **strictly for personal, offline use** (e.g. for
areas without reliable internet access) and is **not affiliated with,
endorsed by, or sponsored by Pearson or Longman**. Do not redistribute,
publish, sell, or otherwise share the generated `.zim` file or the scraped
`source/` content — that would infringe Pearson's copyright. If you use this
tool, you're responsible for complying with ldoceonline.com's Terms of Use
and applicable copyright law in your jurisdiction. Use at your own risk.

## Layout

```
main.py       the scraper
build.sh      ./build.sh source   ->  sets up .venv/, installs deps, fills in source/
              ./build.sh zim      ->  packages source/ into dist/ldoce.zim
requirements.txt  Python dependencies (installed into .venv/ by build.sh)
.venv/        virtual environment, created by build.sh (git-ignored)
wordlist.txt  one headword per line -- the crawl's starting point
source/       scraped output (git-ignored -- see below)
state/        crawl_state.db, the resume/bookkeeping database (git-ignored)
dist/         build artifacts: the 48x48 icon and the final .zim (git-ignored)
```

`source/`, `state/`, and `dist/` each carry their own `.gitignore` containing
just:

```
*
!.gitignore
```

That ignores every file in the folder *except* the `.gitignore` itself, which
is what keeps the folder (and the fact that it exists) tracked in git without
ever letting the multi-gigabyte scraped output, the resume database, or the
built `.zim` into git history.

Why three separate folders instead of one `*` rule at the repo root:
`source/` is exactly what `zimwriterfs` packages into the ZIM, so it has to
stay free of anything that isn't real dictionary content — that's also why
`state/crawl_state.db` (the resume bookkeeping) lives outside of `source/`
rather than alongside it.

## Requirements

- Python 3.10+
- [`zim-tools`](https://github.com/openzim/zim-tools) (for `zimwriterfs`)
- ImageMagick (for `convert`)
- `rsync`

Python dependencies (`httpx`, `beautifulsoup4`, `lxml`, `aiofiles`) are listed in
`requirements.txt` and installed automatically by `build.sh` into a local `.venv/`
-- you don't need to set that up by hand.

## Usage

1. Put one headword per line in `wordlist.txt`.
2. `./build.sh source` — creates/updates `.venv/`, installs `requirements.txt`,
   then scrapes the site into `source/`. Safe to stop (Ctrl+C) and re-run any
   time; it picks up where it left off and only retries pages/assets that
   didn't finish cleanly last time. Also safe to re-run just to pick up new
   dependency versions after editing `requirements.txt`.
3. `./build.sh zim` — builds `dist/ldoce.zim`.
4. Open `dist/ldoce.zim` in [Kiwix](https://www.kiwix.org/en/).

### Table of contents in Kiwix (Ctrl+M)

Each entry page gets extra headings so Kiwix-desktop's table of contents can
jump straight to each dictionary and each part of speech, e.g.:

```
1 Dictionary of Contemporary English
  1.1 verb
  1.2 noun
2 Business Dictionary
  2.1 verb
  2.2 noun
```

The page looks the same: the dictionary heading is the existing
"From Longman ..." line, and the verb/noun headings are invisible jump
targets. The headword itself is left out of the list (you already know which
page you're on): it's still shown as the page title, but drawn by CSS, so
Kiwix doesn't count it as a heading. New pages get them while scraping; pages scraped earlier are upgraded
automatically by `./build.sh zim` (or by hand with `python3 main.py --postprocess`).
This is offline and skips pages that are already done. The same pass also
removes the site's cookie-consent ("Consent Management") button, which does
nothing offline.

You can also open `source/index.html` directly (e.g. via
`python3 -m http.server --directory source`) to browse the scraped site
without building a ZIM first.

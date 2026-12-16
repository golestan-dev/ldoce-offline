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

## Requirements

- Python 3.11+ (required by `libzim`)
- `make`

Everything else, including the ZIM writer
([`libzim`](https://pypi.org/project/libzim/), openZIM's official library), is a
Python package listed in `requirements.txt`.

## Usage

1. Put one headword per line in `wordlist.txt`.
2. Scrape the site into `source/`:

   ```bash
   make scrape
   ```

   The first run creates a virtual environment in `.venv/` and installs the
   dependencies (again whenever `requirements.txt` changes). The scrape is
   safe to stop (Ctrl+C) and re-run any time: it picks up where it left off
   and only retries pages and files that didn't finish cleanly last time.
3. Build the ZIM:

   ```bash
   make zim
   ```

   This writes `dist/ldoceonline.com_en_all_YYYY-MM.zim` (named after the
   [openZIM naming convention](https://wiki.openzim.org/wiki/Content_team/ZIM_Naming_Convention)).
   Building again in the same month replaces that month's file.
4. Optionally, check the result with `make check`, then open the `.zim` in
   [Kiwix](https://www.kiwix.org/en/).

### All recipes

Run `make` on its own to print this list:

| Recipe             | What it does                                                          |
|--------------------|-----------------------------------------------------------------------|
| `make scrape`      | Crawl ldoceonline.com into `source/` (resumable)                      |
| `make zim`         | Update old pages (`postprocess`), then build the ZIM into `dist/`     |
| `make all`         | `scrape`, then `zim`                                                  |
| `make postprocess` | Only bring pages scraped by older versions up to date (offline)       |
| `make check`       | Verify the newest ZIM (or `make check ZIM=path/to/file.zim`)          |
| `make status`      | Show crawl progress, folder sizes and built ZIMs (changes nothing)    |
| `make serve`       | Browse `source/` at <http://localhost:8000> without Kiwix             |
| `make setup`       | Create `.venv/` and install dependencies (the others do this anyway)  |
| `make clean`       | Delete temp files from interrupted runs and Python caches             |
| `make clean-zim`   | Delete the built ZIMs in `dist/`                                      |
| `make distclean`   | `clean` + `clean-zim`, and delete `.venv/`                            |

No recipe ever deletes the scrape (`source/` and `state/`): it can take days
to rebuild. To start over from nothing, delete those two folders yourself.

### Without make

Every step is a plain script, so you can also run them directly once the
virtual environment is set up:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python scripts/scrape.py
python scripts/postprocess.py      # `make zim` runs this before building
python scripts/build_zim.py
python scripts/check_zim.py
python scripts/status.py
```

## Layout

```
Makefile              the recipes (run `make` to list them)
scripts/              one runnable script per step
  scrape.py           crawls the site into source/
  postprocess.py      brings already-scraped pages up to date
  build_zim.py        packages source/ into the .zim
  check_zim.py        verifies a built .zim
  status.py           shows crawl progress and sizes
  lib/                code shared by the scripts (not run directly)
    config.py         paths, crawl settings, ZIM metadata
    cleaning.py       turns a live page into a clean offline page
    toc.py            headings for Kiwix's table of contents (Ctrl+M)
    state.py          the crawl's resume database
    fsutil.py         crash-safe file writes
assets/icon48.png     the ZIM's 48x48 icon (committed)
wordlist.txt          one headword per line -- the crawl's starting point
requirements.txt      Python dependencies
source/               the scraped site, exactly what goes into the ZIM (git-ignored)
state/                crawl_state.db, the resume database (git-ignored)
dist/                 the built .zim files (git-ignored)
```

`source/`, `state/`, `dist/` and `.venv/` are created when needed and ignored
by the repository's `.gitignore`, so the multi-gigabyte scraped output, the
resume database and the built `.zim` never end up in git history.

`state/` is kept apart from `source/` so that `source/` holds nothing but the
site. If you scraped with an older version of this project, the database is
still in `source/crawl_state.db`; the next `make scrape` moves it to `state/`
automatically. The ZIM builder never packs it either way.

## Table of contents in Kiwix (Ctrl+M)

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
targets. The big page title is removed: it repeated the headword shown at
the start of each entry (and in the Kiwix tab), and kept the list from
starting at the dictionaries. The site's cookie-consent ("Consent
Management") button, which does nothing offline, is removed too.

New pages get all this while scraping. Pages scraped by an older version are
updated automatically when you run `make zim` (or on their own with
`make postprocess`). This runs offline and skips pages
that are already up to date.


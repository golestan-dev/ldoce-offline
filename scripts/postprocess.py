#!/usr/bin/env python3
"""Brings pages scraped by older versions of this project up to date.

Usage: python scripts/postprocess.py  (or: make postprocess)

The scraper never reopens a finished page, so when the cleaning rules change
(Kiwix Ctrl+M headings, removing the consent button, removing the big page
title), pages already on disk need this pass. It runs offline, is safe to
repeat, and skips up-to-date files without parsing them, so it's quick on
re-runs. `make zim` runs it automatically before building.
"""
import os
from concurrent.futures import ProcessPoolExecutor

from bs4 import BeautifulSoup

from lib import config
from lib.cleaning import stringify_and_format
from lib.fsutil import TMP_MARKER, atomic_write_sync
from lib.toc import TOC_STYLE_ID, add_toc_headings

# Leftovers from the live site that older scrapes kept.
LEFTOVER_SELECTORS = ['[id^="didomi"]']
LEFTOVER_MARKERS = ['didomi']   # cheap text check: is any leftover possibly in this file?


def _postprocess_file(path, is_topic_page):
    """Returns True if the file was changed. Runs in a worker process."""
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    needs_toc = not is_topic_page and TOC_STYLE_ID not in html
    needs_cleanup = any(m in html for m in LEFTOVER_MARKERS)
    if not needs_toc and not needs_cleanup:
        return False  # already done -- cheap check, no parsing

    soup = BeautifulSoup(html, "lxml")
    changed = False
    for selector in LEFTOVER_SELECTORS:
        for tag in soup.select(selector):
            tag.decompose()
            changed = True
    if needs_toc:
        add_toc_headings(soup)
        changed = changed or soup.find("style", id=TOC_STYLE_ID) is not None
    if not changed:
        return False

    atomic_write_sync(path, stringify_and_format(soup))
    return True


def _html_files(folder):
    if not os.path.isdir(folder):
        return []
    return [os.path.join(folder, n) for n in os.listdir(folder)
            if n.endswith(".html") and TMP_MARKER not in n]


def postprocess_existing_pages():
    pages = [(p, False) for p in _html_files(config.DIRS["html"])]
    pages += [(p, True) for p in _html_files(config.DIRS["topics"])]
    print(f"Updating {len(pages)} already-scraped pages (TOC headings, leftover cleanup) ...")
    if not pages:
        return

    changed = 0
    paths, is_topic = zip(*pages)
    with ProcessPoolExecutor() as pool:
        for i, did_change in enumerate(pool.map(_postprocess_file, paths, is_topic, chunksize=64), 1):
            changed += did_change
            if i % 5000 == 0:
                print(f"  {i}/{len(pages)} checked, {changed} updated")
    print(f"Done: {changed} pages updated, {len(pages) - changed} already up to date.")


if __name__ == "__main__":
    postprocess_existing_pages()

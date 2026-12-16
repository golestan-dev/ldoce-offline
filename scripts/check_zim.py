#!/usr/bin/env python3
"""Checks a built ZIM: integrity, metadata, icon, main page, search, and that the
links inside its pages point at files that are actually in it.

Usage: python scripts/check_zim.py [path/to/file.zim]   (default: newest in dist/)
       (or: make check)
Exits with an error if something is wrong.
"""
import os
import posixpath
import re
import sys
from urllib.parse import unquote, urlparse

from libzim.reader import Archive
from libzim.suggestion import SuggestionSearcher

from lib import config

# The scraper writes every attribute with double quotes, so a regex is enough
# (and far faster than parsing tens of thousands of pages).
LINK_RE = re.compile(rb'(?:href|src|data-src-mp3)="([^"]*)"')
CSS_URL_RE = re.compile(rb'url\(\s*[\'"]?(.*?)[\'"]?\s*\)')
REQUIRED_METADATA = ("Name", "Title", "Description", "Language", "Creator", "Publisher", "Date")


def newest_zim():
    zims = [os.path.join(config.DIST_DIR, n) for n in os.listdir(config.DIST_DIR)
            if n.endswith(".zim")] if os.path.isdir(config.DIST_DIR) else []
    if not zims:
        raise SystemExit("No .zim in dist/ -- run 'make zim' first.")
    return max(zims, key=os.path.getmtime)


def local_target(page_path, ref):
    """The ZIM path a link points to, or None if it's not a local file link."""
    ref = ref.decode("utf-8", "replace")
    if not ref or ref.startswith(("#", "javascript:", "data:", "mailto:")):
        return None
    parsed = urlparse(ref)
    if parsed.scheme or parsed.netloc:
        return None  # a link to the live site (e.g. <link rel="canonical">), not a file in the ZIM
    return posixpath.normpath(posixpath.join(posixpath.dirname(page_path), unquote(parsed.path)))


def main():
    zim_path = sys.argv[1] if len(sys.argv) > 1 else newest_zim()
    print(f"Checking {zim_path}")
    zim = Archive(zim_path)
    problems = []

    def ok(condition, good, bad):
        print(f"  {'ok  ' if condition else 'FAIL'} {good if condition else bad}")
        if not condition:
            problems.append(bad)

    ok(zim.check(), "checksum matches", "checksum mismatch: the file is damaged")

    missing_meta = [k for k in REQUIRED_METADATA if k not in zim.metadata_keys]
    ok(not missing_meta, "metadata: " + ", ".join(
        f"{k}={bytes(zim.get_metadata(k)).decode()!r}" for k in ("Name", "Title", "Date") if k in zim.metadata_keys),
        f"missing metadata: {missing_meta}")

    ok(48 in [info.width for info in zim.get_illustrations_info()] if hasattr(zim, "get_illustrations_info")
       else 48 in zim.get_illustration_sizes(), "48x48 icon present", "no 48x48 icon")

    ok(zim.has_main_entry, f"main page: {zim.main_entry.get_item().path if zim.has_main_entry else ''}",
       "no main page")
    ok(zim.has_fulltext_index and zim.has_title_index, "search indexes present", "search index missing")

    # Every file packed from source/ (if it's still here) is in the ZIM.
    paths = [zim.get_entry_by_id(i).path for i in range(zim.entry_count)]
    in_zim = set(paths)
    if os.path.isdir(config.SOURCE_DIR):
        expected = set()
        for root, dirs, files in os.walk(config.SOURCE_DIR):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                if not name.startswith(".") and ".tmp-" not in name and not name.startswith("crawl_state.db"):
                    expected.add(os.path.relpath(os.path.join(root, name), config.SOURCE_DIR).replace(os.sep, "/"))
        missing = sorted(expected - in_zim)
        ok(not missing, f"all {len(expected)} files from source/ are in the ZIM",
           f"{len(missing)} files from source/ are missing, e.g. {missing[:3]}")
    else:
        print(f"  --   source/ not found; skipping the file comparison ({len(paths)} files in ZIM)")

    # Search: a word page should be found by its own title.
    sample = next((p for p in paths if p.startswith("dictionary/")), None)
    if sample:
        title = zim.get_entry_by_path(sample).title
        found = SuggestionSearcher(zim).suggest(title)
        results = list(found.get_results(0, 20))
        ok(sample in results, f"search finds '{title}'", f"search for '{title}' doesn't find {sample}")

    # Links: files (styles, images, fonts, audio) must all be there. Links to word
    # pages can legitimately be missing when the site has no page for that word.
    broken_files, broken_pages, checked = {}, set(), 0
    for path in paths:
        if path.endswith(".html"):
            refs = LINK_RE.findall(bytes(zim.get_entry_by_path(path).get_item().content))
        elif path.endswith(".css"):
            refs = CSS_URL_RE.findall(bytes(zim.get_entry_by_path(path).get_item().content))
        else:
            continue
        for ref in refs:
            target = local_target(path, ref)
            if target is None:
                continue
            checked += 1
            if target in in_zim:
                continue
            if target.endswith(".html"):
                broken_pages.add(target)
            else:
                broken_files.setdefault(target, path)
    ok(not broken_files, f"all {checked} links checked; every style, image, font and audio file is there",
       f"{len(broken_files)} linked files are missing, e.g. "
       + ", ".join(f"{t} (from {p})" for t, p in list(broken_files.items())[:3]))
    if broken_pages:
        print(f"  info {len(broken_pages)} linked word/topic pages aren't in the ZIM "
              f"(the site had no page for them, or the crawl hasn't reached them yet)")

    if problems:
        raise SystemExit(f"\n{len(problems)} problem(s) found.")
    print("\nAll good.")


if __name__ == "__main__":
    main()

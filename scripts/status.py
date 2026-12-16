#!/usr/bin/env python3
"""Shows how far the crawl has got and what's been built. Read-only: changes nothing.

Usage: python scripts/status.py  (or: make status)
"""
import os
import sqlite3

from lib import config


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def folder_stats(folder):
    count = size = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            count += 1
            size += os.path.getsize(os.path.join(root, name))
    return count, size


def crawl_status():
    db_path = next((p for p in (config.STATE_DB, config.LEGACY_STATE_DB) if os.path.exists(p)), None)
    if not db_path:
        print("Crawl:  not started yet (run 'make scrape').")
        return
    # Read-only connection: never creates, migrates or locks anything.
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        pages = dict(conn.execute("SELECT status, COUNT(*) FROM pages GROUP BY status").fetchall())
        missing_final = conn.execute(
            "SELECT COUNT(*) FROM asset_404s WHERE attempts >= ?", (config.MAX_404_RETRIES,)).fetchone()[0]
        missing_retry = conn.execute(
            "SELECT COUNT(*) FROM asset_404s WHERE attempts < ?", (config.MAX_404_RETRIES,)).fetchone()[0]
    finally:
        conn.close()
    complete, incomplete = pages.get("complete", 0), pages.get("incomplete", 0)
    print(f"Crawl:  {complete} pages finished, {incomplete} waiting for a retry   ({db_path})")
    print(f"        missing files (404): {missing_final} accepted as gone, {missing_retry} to re-check")
    if incomplete:
        print("        -> run 'make scrape' again to retry the unfinished pages")


def source_status():
    if not os.path.isdir(config.SOURCE_DIR):
        return
    print(f"Source: {config.SOURCE_DIR}")
    for label, folder in (("word pages", config.DIRS["html"]), ("topic pages", config.DIRS["topics"]),
                          ("audio", os.path.join(config.SOURCE_DIR, "media", "audio"))):
        if os.path.isdir(folder):
            count, size = folder_stats(folder)
            print(f"        {label:12} {count:>8} files  {human_size(size):>8}")
    count, size = folder_stats(config.SOURCE_DIR)
    print(f"        {'total':12} {count:>8} files  {human_size(size):>8}")
    if not os.path.exists(os.path.join(config.SOURCE_DIR, "index.html")):
        print("        (no index.html yet: the crawl hasn't finished a full run)")


def dist_status():
    zims = sorted(n for n in os.listdir(config.DIST_DIR) if n.endswith(".zim")) if os.path.isdir(config.DIST_DIR) else []
    if not zims:
        print("ZIM:    none built yet (run 'make zim').")
        return
    for name in zims:
        print(f"ZIM:    {name}  {human_size(os.path.getsize(os.path.join(config.DIST_DIR, name)))}")


if __name__ == "__main__":
    crawl_status()
    source_status()
    dist_status()

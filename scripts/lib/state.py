"""The crawl's resume database (state/crawl_state.db).

Remembers which pages are finished, which need another try, and which missing
(404) assets have already been re-checked, so a stopped crawl picks up where it
left off.
"""
import json
import os
import sqlite3

from . import config

# SQLite's companion files in WAL mode. They belong to the database and must
# always move together with it.
_DB_SUFFIXES = ("", "-wal", "-shm")


def migrate_legacy_db():
    """Older versions kept the database inside source/. Move it (with its
    companion files) to state/, unless a database is already there."""
    if not os.path.exists(config.LEGACY_STATE_DB):
        return
    if os.path.exists(config.STATE_DB):
        print(f"Note: found both {config.LEGACY_STATE_DB} and {config.STATE_DB}; "
              f"using the second. Delete whichever one is stale.")
        return
    os.makedirs(config.STATE_DIR, exist_ok=True)
    for suffix in _DB_SUFFIXES:
        old = config.LEGACY_STATE_DB + suffix
        if os.path.exists(old):
            os.replace(old, config.STATE_DB + suffix)
    print(f"Moved the crawl database to {config.STATE_DB}.")


def init_db():
    migrate_legacy_db()
    os.makedirs(config.STATE_DIR, exist_ok=True)
    conn = sqlite3.connect(config.STATE_DB)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pages (
            url TEXT PRIMARY KEY,
            status TEXT NOT NULL,   -- 'complete' or 'incomplete'
            links TEXT NOT NULL     -- JSON array of internal urls discovered on this page
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS asset_404s (
            url TEXT PRIMARY KEY,
            attempts INTEGER NOT NULL
        )
    """)
    conn.commit()
    return conn


def load_state(conn):
    """Returns {url: (status, [links])} for everything crawled in a previous run."""
    cur = conn.execute("SELECT url, status, links FROM pages")
    return {url: (status, json.loads(links_json)) for url, status, links_json in cur.fetchall()}


def get_404_attempts(conn, url):
    row = conn.execute("SELECT attempts FROM asset_404s WHERE url = ?", (url,)).fetchone()
    return row[0] if row else 0


def bump_404_attempts(conn, url):
    conn.execute(
        "INSERT INTO asset_404s(url, attempts) VALUES (?, 1) "
        "ON CONFLICT(url) DO UPDATE SET attempts = attempts + 1",
        (url,),
    )
    conn.commit()


def save_page_state(conn, url, status, links):
    conn.execute(
        "INSERT INTO pages(url, status, links) VALUES (?, ?, ?) "
        "ON CONFLICT(url) DO UPDATE SET status=excluded.status, links=excluded.links",
        (url, status, json.dumps(links)),
    )
    conn.commit()

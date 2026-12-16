#!/usr/bin/env python3
"""Packages source/ into dist/<name>_<YYYY-MM>.zim with openZIM's libzim.

Usage: python scripts/build_zim.py  (or: make zim, which first runs postprocess.py
so pages scraped by older versions are up to date)

Writing the ZIM ourselves (instead of running zimwriterfs on the folder) means
we choose exactly which files go in: hidden files, temp files from an
interrupted write and the crawl database are simply never added, so nothing
ever has to be moved out of source/ and back.
"""
import datetime
import html
import mimetypes
import os
import re
import struct

from libzim.writer import Creator, FileProvider, Hint, Item

from lib import config
from lib.fsutil import TMP_MARKER, remove_partial_writes

MAIN_PAGE = "index.html"

# Types Python's mimetypes table may not know (it varies by OS).
EXTRA_MIMETYPES = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "application/javascript",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".webp": "image/webp",
    ".mp3": "audio/mpeg",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".eot": "application/vnd.ms-fontobject",
}

# Already-compressed formats: compressing them again only wastes time.
NO_COMPRESS_PREFIXES = ("audio/", "video/", "font/woff")
NO_COMPRESS_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}

TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def guess_mimetype(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in EXTRA_MIMETYPES:
        return EXTRA_MIMETYPES[ext]
    return mimetypes.guess_type(path)[0] or "application/octet-stream"


def should_compress(mimetype):
    return not (mimetype.startswith(NO_COMPRESS_PREFIXES) or mimetype in NO_COMPRESS_TYPES)


def read_html_title(fs_path):
    """The page's <title>, which the scraper already set to just the headword.
    Kiwix shows it in search suggestions and in the tab."""
    with open(fs_path, "rb") as f:
        head = f.read(16384)  # <title> is near the top; no need to read big pages whole
    m = TITLE_RE.search(head)
    if not m:
        return ""
    return html.unescape(m.group(1).decode("utf-8", "replace")).strip()


class FileItem(Item):
    def __init__(self, zim_path, fs_path, mimetype, title, front_article):
        super().__init__()
        self._zim_path = zim_path
        self._fs_path = fs_path
        self._mimetype = mimetype
        self._title = title
        self._front = front_article

    def get_path(self):
        return self._zim_path

    def get_title(self):
        return self._title

    def get_mimetype(self):
        return self._mimetype

    def get_contentprovider(self):
        return FileProvider(self._fs_path)

    def get_hints(self):
        # FRONT_ARTICLE = a real page a reader may want to open, as opposed to a
        # stylesheet or audio clip; Kiwix uses it for search and random article.
        return {Hint.FRONT_ARTICLE: self._front,
                Hint.COMPRESS: should_compress(self._mimetype)}


def iter_source_files(source_dir):
    """Yields (zim_path, fs_path) for every file that belongs in the ZIM, sorted."""
    for root, dirs, files in os.walk(source_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.startswith(".") or TMP_MARKER in name or name.startswith("crawl_state.db"):
                continue  # .gitignore, interrupted writes, an old crawl database
            fs_path = os.path.join(root, name)
            zim_path = os.path.relpath(fs_path, source_dir).replace(os.sep, "/")
            yield zim_path, fs_path


def read_icon(path):
    """Returns the PNG bytes, after checking it really is a 48x48 PNG."""
    if not os.path.exists(path):
        raise SystemExit(f"{path} is missing -- the ZIM needs a 48x48 PNG icon there.")
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise SystemExit(f"{path} is not a PNG file.")
    width, height = struct.unpack(">II", data[16:24])
    if (width, height) != (48, 48):
        raise SystemExit(f"{path} is {width}x{height}; it must be exactly 48x48 "
                         f"(pad it with a transparent border if needed).")
    return data


def build_zim():
    source_dir = config.SOURCE_DIR
    if not os.path.exists(os.path.join(source_dir, MAIN_PAGE)):
        raise SystemExit(f"{os.path.join(source_dir, MAIN_PAGE)} is missing -- the scrape "
                         f"didn't finish. Run 'make scrape' again.")
    icon = read_icon(config.ICON_FILE)  # check before the long part

    removed = remove_partial_writes(source_dir)
    if removed:
        print(f"Removed {removed} leftover temp file(s) from an interrupted write.")

    today = datetime.date.today()
    os.makedirs(config.DIST_DIR, exist_ok=True)
    out_path = os.path.join(config.DIST_DIR, f"{config.ZIM_NAME}_{today:%Y-%m}.zim")
    # Build under a temporary name and rename at the end: an interrupted build
    # never leaves a broken file under the real name, and rebuilding in the same
    # month simply replaces the previous file.
    tmp_path = out_path + ".partial"
    if os.path.exists(tmp_path):
        os.remove(tmp_path)

    print(f"Writing {out_path} ...")
    count = 0
    with Creator(tmp_path).config_indexing(True, config.ZIM_LANGUAGE) as creator:
        creator.set_mainpath(MAIN_PAGE)
        creator.add_illustration(icon, 48)
        for name, value in {
            "Name": config.ZIM_NAME,
            "Title": config.ZIM_TITLE,
            "Description": config.ZIM_DESCRIPTION,
            "Language": config.ZIM_LANGUAGE,
            "Creator": config.ZIM_CREATOR,
            "Publisher": config.ZIM_PUBLISHER,
            "Date": today.isoformat(),
        }.items():
            creator.add_metadata(name, value)

        for zim_path, fs_path in iter_source_files(source_dir):
            mimetype = guess_mimetype(fs_path)
            is_html = mimetype == "text/html"
            title = read_html_title(fs_path) if is_html else ""
            creator.add_item(FileItem(zim_path, fs_path, mimetype, title, front_article=is_html))
            count += 1
            if count % 10000 == 0:
                print(f"  {count} files added")
        print(f"  {count} files added; compressing and indexing (this is the slow part) ...")

    os.replace(tmp_path, out_path)
    print(f"Done: {out_path}")
    return out_path


if __name__ == "__main__":
    build_zim()

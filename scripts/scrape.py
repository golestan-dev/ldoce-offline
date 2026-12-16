#!/usr/bin/env python3
"""Crawls ldoceonline.com into source/.   Usage: python scripts/scrape.py  (or: make scrape)

Resumable: progress is kept in state/crawl_state.db, so the crawl can be stopped
(Ctrl+C) and re-run any time. Finished pages are never fetched again; pages that
had a failed download are re-tried on the next run.
"""
import asyncio
import os
import re
from urllib.parse import unquote, urljoin, urlparse

import aiofiles
import httpx
from bs4 import BeautifulSoup

from lib import config, state
from lib.cleaning import clean_html, stringify_and_format
from lib.fsutil import atomic_write

TRANSLATION_DICTIONARIES = ['english-spanish', 'english-japanese', 'english-korean',
                            'japanese-english', 'spanish-english']
FONT_EXTENSIONS = ['.woff', '.ttf', '.eot', '.svg', '.woff2']


class LDOCEScraper:
    def __init__(self, db_conn):
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
        }

        limits = httpx.Limits(max_connections=500, max_keepalive_connections=100)
        self.client = httpx.AsyncClient(http2=True, headers=headers, limits=limits, timeout=20.0, follow_redirects=True)
        self.semaphore = asyncio.Semaphore(config.MAX_CONCURRENT_REQUESTS)
        self.downloaded_assets = set()
        self.visited_pages = set()
        # A shared resource (common.css, the favicon, a logo image...) is referenced
        # by nearly every page. If it has a rough patch, every page using it becomes
        # 'incomplete', and on the *next* run each one would independently retry the
        # exact same dead URL with full backoff -- turning one flaky asset into
        # thousands of redundant slow requests. This cache makes each distinct URL
        # fail at most once per run; every other page just gets the cached failure.
        self.failed_this_run = set()
        self.db = db_conn

    async def close(self):
        await self.client.aclose()
        self.db.close()

    # --- network ---

    async def fetch_with_retry(self, url, expect_text=False):
        """Returns Response object on success, 404 on missing, or None on network failure."""
        for attempt in range(config.MAX_RETRIES):
            try:
                async with self.semaphore:
                    response = await self.client.get(url)
                    if response.status_code == 404:
                        return 404
                    response.raise_for_status()

                    if expect_text:
                        response.encoding = 'utf-8'
                    return response

            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    return 404
                if attempt == config.MAX_RETRIES - 1:
                    print(f"Failed {url} after {config.MAX_RETRIES} attempts.")
                    return None
                await asyncio.sleep(1.5 ** attempt)

            except Exception:
                if attempt == config.MAX_RETRIES - 1:
                    print(f"Failed {url} after {config.MAX_RETRIES} attempts.")
                    return None
                await asyncio.sleep(1.5 ** attempt)
        return None

    def _missing_asset_is_final(self, url):
        """A 404 could be a transient/misconfigured response -- give it a few more
        separate runs before accepting it as genuinely missing. Returns True once
        we've accepted it; otherwise records this attempt and returns False."""
        if state.get_404_attempts(self.db, url) < config.MAX_404_RETRIES:
            state.bump_404_attempts(self.db, url)
            self.failed_this_run.add(url)
            return False
        self.downloaded_assets.add(url)
        return True

    # --- local paths ---

    def sanitize_filename(self, name):
        name = unquote(name)
        return re.sub(r'[<>:"/\\|?*]', '_', name)

    def get_page_local_path(self, url):
        parsed = urlparse(url)
        path = parsed.path.strip('/')
        path_parts = path.split('/')

        if len(path_parts) >= 2 and path_parts[0] == 'dictionary':
            if path_parts[1] in TRANSLATION_DICTIONARIES:
                return None
            name = path_parts[-1]
            if not name:
                return None
            return os.path.join(config.DIRS['html'], f"{self.sanitize_filename(name)}.html")

        elif len(path_parts) >= 1 and '-topic' in path_parts[0]:
            if len(path_parts) == 1:
                # e.g. /Biology-topic/ or /Biology-topic-full/ -> the topic listing page itself
                name = path_parts[0]
                return os.path.join(config.DIRS['topics'], f"{self.sanitize_filename(name)}.html")
            else:
                # e.g. /Biology-topic/life-form -> this is a word, not a topic page.
                # Point it at the same dictionary entry file that /dictionary/life-form
                # would use, rather than colliding with Biology-topic.html.
                word = path_parts[-1]
                if not word:
                    return None
                return os.path.join(config.DIRS['html'], f"{self.sanitize_filename(word)}.html")

        return None

    def get_asset_local_path(self, url, asset_type):
        parsed = urlparse(url)
        filename = os.path.basename(parsed.path)
        if not filename:
            filename = "index.html"
        filename = re.sub(r'[\?#].*$', '', filename)
        return os.path.join(config.DIRS[asset_type], filename)

    def audio_asset_type(self, span_classes):
        """Classify an audio span by its accent so bre/ame/exa clips never collide."""
        classes = span_classes or []
        if 'brefile' in classes:
            return 'audio_bre'
        if 'amefile' in classes:
            return 'audio_ame'
        if 'exafile' in classes:
            return 'audio_exa'
        return 'audio_other'

    # --- assets ---

    async def download_asset(self, url, asset_type):
        """Returns (path_or_url, success). success=False means the caller should
        mark the containing page 'incomplete' so it gets retried next run."""
        if not url.startswith('http'):
            url = urljoin(config.BASE_URL, url)

        local_path = self.get_asset_local_path(url, asset_type)
        relative_path = f"../{config.ASSET_SUBPATHS[asset_type]}/{os.path.basename(local_path)}".replace(os.sep, "/")

        if os.path.exists(local_path):
            self.downloaded_assets.add(url)
            return relative_path, True

        if url in self.downloaded_assets:
            return relative_path, True

        if url in self.failed_this_run:
            return url, False

        response = await self.fetch_with_retry(url)

        if response == 404:
            if self._missing_asset_is_final(url):
                return relative_path, True  # accepted as permanent after enough retries
            return url, False
        elif response is None:
            # Network failure -> keep the live URL so the page still works, but
            # flag it so this page gets retried next run instead of being
            # silently treated as finished forever.
            self.failed_this_run.add(url)
            return url, False
        else:
            await atomic_write(local_path, response.content, binary=True)
            self.downloaded_assets.add(url)
            return relative_path, True

    async def process_css(self, css_url):
        if not css_url.startswith('http'):
            css_url = urljoin(config.BASE_URL, css_url)

        local_css_path = self.get_asset_local_path(css_url, "css")
        relative_css_path = f"../css/{os.path.basename(local_css_path)}"

        css_content = None
        css_complete = True

        if os.path.exists(local_css_path):
            self.downloaded_assets.add(css_url)
            async with aiofiles.open(local_css_path, 'r', encoding='utf-8') as f:
                css_content = await f.read()
        elif css_url in self.downloaded_assets:
            return relative_css_path, True
        elif css_url in self.failed_this_run:
            return css_url, False
        else:
            response = await self.fetch_with_retry(css_url, expect_text=True)
            if response == 404:
                if self._missing_asset_is_final(css_url):
                    return relative_css_path, True
                return css_url, False
            elif response is None:
                self.failed_this_run.add(css_url)
                return css_url, False

            css_content = response.text
            self.downloaded_assets.add(css_url)

        urls = re.findall(r'url\(\s*(?:[\'"]?)(.*?)(?:[\'"]?)\s*\)', css_content)
        modified = False

        for asset_url in set(urls):
            if asset_url.startswith('data:'):
                continue

            clean_url = re.sub(r'[\?#].*$', '', asset_url)
            full_asset_url = urljoin(css_url, clean_url)
            target_dir = "fonts" if any(ext in clean_url.lower() for ext in FONT_EXTENSIONS) else "media"

            local_asset_path = self.get_asset_local_path(full_asset_url, target_dir)
            asset_filename = os.path.basename(local_asset_path)
            new_relative_path = f"../{target_dir}/{asset_filename}"

            if os.path.exists(local_asset_path):
                self.downloaded_assets.add(full_asset_url)
                if asset_url != new_relative_path:
                    css_content = css_content.replace(asset_url, new_relative_path)
                    modified = True
                continue

            if full_asset_url in self.failed_this_run:
                css_complete = False
                continue

            if full_asset_url not in self.downloaded_assets:
                asset_resp = await self.fetch_with_retry(full_asset_url)
                if asset_resp == 404:
                    if not self._missing_asset_is_final(full_asset_url):
                        css_complete = False
                        continue
                    css_content = css_content.replace(asset_url, new_relative_path)
                    modified = True
                elif asset_resp is None:
                    self.failed_this_run.add(full_asset_url)
                    css_complete = False  # leave the original (possibly remote) url in place, retry next run
                else:
                    self.downloaded_assets.add(full_asset_url)
                    await atomic_write(local_asset_path, asset_resp.content, binary=True)
                    css_content = css_content.replace(asset_url, new_relative_path)
                    modified = True

        if modified or not os.path.exists(local_css_path):
            await atomic_write(local_css_path, css_content, binary=False)

        return relative_css_path, css_complete

    # --- pages ---

    async def process_page(self, url, queue):
        page_local_path = self.get_page_local_path(url)
        if not page_local_path:
            return

        print(f"Processing: {url}...")
        page_complete = True  # flipped to False the moment anything falls back to a live URL
        html_content = None

        # Prefer the local copy: the page markup itself rarely changes, and re-reading
        # it (rather than re-fetching over the network) lets us retry only the assets
        # that failed last time, using the data-orig-url we stashed on each tag.
        if os.path.exists(page_local_path):
            async with aiofiles.open(page_local_path, 'r', encoding='utf-8') as f:
                html_content = await f.read()
        else:
            response = await self.fetch_with_retry(url, expect_text=True)
            if response == 404 or response is None:
                return
            html_content = response.text

        soup = await asyncio.to_thread(BeautifulSoup, html_content, 'lxml')
        current_dir = os.path.dirname(page_local_path)

        logo_link = soup.select_one('a.logo_link')
        if logo_link:
            logo_link['href'] = _rel_link(os.path.join(config.SOURCE_DIR, "index.html"), current_dir)

        discovered_links = []

        # Extract links BEFORE cleaning the HTML
        for a in soup.find_all('a', href=True):
            href = a.get('data-orig-url') or a['href']
            if href.startswith('#') or href.startswith('javascript:'):
                continue

            full_url = urljoin(url, href)
            target_local_path = self.get_page_local_path(full_url)

            if target_local_path:
                a['data-orig-url'] = full_url
                a['href'] = _rel_link(target_local_path, current_dir)
                clean_url = full_url.split('#')[0]
                discovered_links.append(clean_url)

                if clean_url not in self.visited_pages:
                    self.visited_pages.add(clean_url)
                    queue.put_nowait(clean_url)
            else:
                a['data-orig-url'] = full_url
                a['href'] = "javascript:void(0);"
                a['title'] = "Not available offline"

        soup = await asyncio.to_thread(clean_html, soup)

        # Assets (using data-orig-url so re-processing never mutates an already-local path)
        for link in soup.find_all('link'):
            rel = link.get('rel', [])
            if isinstance(rel, str):
                rel = [rel]
            rel_lower = [r.lower() for r in rel]

            if 'stylesheet' in rel_lower:
                css_url = link.get('data-orig-url') or link.get('href')
                if css_url:
                    full_css_url = urljoin(url, css_url)
                    rel_path, ok = await self.process_css(full_css_url)
                    if not ok:
                        page_complete = False
                    link['data-orig-url'] = full_css_url
                    link['href'] = rel_path
            elif 'icon' in rel_lower:
                icon_url = link.get('data-orig-url') or link.get('href')
                if icon_url:
                    full_icon_url = urljoin(url, icon_url)
                    rel_path, ok = await self.download_asset(full_icon_url, "media")
                    if not ok:
                        page_complete = False
                    link['data-orig-url'] = full_icon_url
                    link['href'] = rel_path

        for img in soup.find_all('img'):
            img_url = img.get('data-orig-url') or img.get('src')
            if img_url:
                full_img_url = urljoin(url, img_url)
                rel_path, ok = await self.download_asset(full_img_url, "media")
                if not ok:
                    page_complete = False
                img['data-orig-url'] = full_img_url
                img['src'] = rel_path

        for span in soup.find_all('span', attrs={'data-src-mp3': True}):
            mp3_url = span.get('data-orig-url') or span['data-src-mp3']
            full_mp3_url = urljoin(url, mp3_url)
            audio_type = self.audio_asset_type(span.get('class'))
            rel_path, ok = await self.download_asset(full_mp3_url, audio_type)
            if not ok:
                page_complete = False

            span['data-orig-url'] = full_mp3_url
            span['data-src-mp3'] = rel_path
            span['onclick'] = "ldocePlay(this);"
            span['style'] = "cursor: pointer;"

        cleaned_html = await asyncio.to_thread(stringify_and_format, soup)
        await atomic_write(page_local_path, cleaned_html, binary=False)

        # No `await` inside this call, and asyncio is single-threaded,
        # so this can't interleave with another coroutine's write.
        state.save_page_state(self.db, url, "complete" if page_complete else "incomplete", discovered_links)


def _rel_link(target_path, from_dir):
    """Relative link between two files in source/, always with '/' (also on Windows)."""
    return os.path.relpath(target_path, from_dir).replace(os.sep, "/")


async def write_welcome_page():
    """(Re)writes source/index.html. Every scraped page's logo links back here,
    and it's the page Kiwix opens first."""
    logo_rel = None
    for candidate in ("media/logo.svg", "media/logo_smartphone.svg"):
        if os.path.exists(os.path.join(config.SOURCE_DIR, candidate)):
            logo_rel = candidate
            break

    logo_html = f'<img src="{logo_rel}" alt="Longman" style="max-width:220px;display:block;margin:0 auto 24px;">' if logo_rel else ""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Longman Dictionary of Contemporary English (offline)</title>
<style>
  body {{ font-family: -apple-system, Arial, sans-serif; max-width: 640px; margin: 10vh auto; padding: 0 24px; color: #222; text-align: center; }}
  h1 {{ color: #1c3f94; font-size: 1.4em; }}
  p {{ line-height: 1.5; color: #444; }}
</style>
</head>
<body>
{logo_html}
<h1>Longman Dictionary of Contemporary English</h1>
<p>This is an offline mirror of ldoceonline.com, packaged for use without an internet connection.</p>
<p>Use your Kiwix search bar to look up any word, phrase, or expression.</p>
</body>
</html>
"""
    await atomic_write(os.path.join(config.SOURCE_DIR, "index.html"), html, binary=False)


async def _worker(name, queue, scraper):
    while True:
        url = await queue.get()
        try:
            await scraper.process_page(url, queue)
        except Exception as e:
            print(f"Worker {name} exception on {url}: {e}")
        finally:
            queue.task_done()


async def scrape():
    config.ensure_source_dirs()

    if not os.path.exists(config.WORDLIST_FILE):
        with open(config.WORDLIST_FILE, 'w', encoding='utf-8') as f:
            f.write("hello\nmango\ndeposit\nset\n")
        print(f"Created a sample '{config.WORDLIST_FILE}'. Put one headword per line in it.")

    conn = state.init_db()
    pages_state = state.load_state(conn)
    print(f"Loaded {len(pages_state)} previously-seen pages from {config.STATE_DB}.")

    scraper = LDOCEScraper(conn)
    queue = asyncio.Queue()

    # Seed from persisted state:
    #  - complete pages are never reopened; only their already-discovered links
    #    get (re-)queued if we haven't visited them yet.
    #  - incomplete pages are requeued so failed assets get retried.
    for url, (status, links) in pages_state.items():
        scraper.visited_pages.add(url)
        if status == "complete":
            for link in links:
                if link not in scraper.visited_pages:
                    scraper.visited_pages.add(link)
                    queue.put_nowait(link)
        else:
            queue.put_nowait(url)

    workers = [asyncio.create_task(_worker(f'w-{i}', queue, scraper))
               for i in range(config.MAX_CONCURRENT_REQUESTS)]

    print(f"Seeding queue from {config.WORDLIST_FILE}...")
    async with aiofiles.open(config.WORDLIST_FILE, 'r', encoding='utf-8') as f:
        async for line in f:
            word = line.strip()
            if word:
                url = f"{config.BASE_URL}/dictionary/{word}"
                if url not in scraper.visited_pages:
                    scraper.visited_pages.add(url)
                    queue.put_nowait(url)

    try:
        await queue.join()
    finally:
        for w in workers:
            w.cancel()
        await scraper.close()

    await write_welcome_page()
    print("\nScraping completely finished!")


def main():
    try:
        asyncio.run(scrape())
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to continue where it left off.")


if __name__ == "__main__":
    main()

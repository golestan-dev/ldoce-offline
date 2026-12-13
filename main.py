import asyncio
import httpx
from bs4 import BeautifulSoup
import os
import sqlite3
import json
import uuid
from urllib.parse import urljoin, urlparse, unquote
import aiofiles
import re

# --- CONFIGURATION ---
BASE_URL = "https://www.ldoceonline.com"
OUTPUT_DIR = "./source"           # this whole tree is exactly what zimwriterfs packs into the ZIM
MAX_CONCURRENT_REQUESTS = 50
WORDLIST_FILE = "wordlist.txt"
MAX_RETRIES = 3
MAX_404_RETRIES = 3  # how many separate *runs* a 404 gets re-checked before we accept it as permanent
STATE_DB = os.path.join(OUTPUT_DIR, "crawl_state.db")

# Every asset "type" maps to a directory *relative to OUTPUT_DIR*. Audio is split
# by accent (bre/ame/exa) so files from different pronunciation folders on the
# source site can never collide once we flatten to just a basename.
ASSET_SUBPATHS = {
    "media": "media",
    "audio_bre": os.path.join("media", "audio", "bre"),
    "audio_ame": os.path.join("media", "audio", "ame"),
    "audio_exa": os.path.join("media", "audio", "exa"),
    "audio_other": os.path.join("media", "audio", "other"),
    "fonts": "fonts",
    "css": "css",
}

DIRS = {key: os.path.join(OUTPUT_DIR, sub) for key, sub in ASSET_SUBPATHS.items()}
DIRS["html"] = os.path.join(OUTPUT_DIR, "dictionary")
DIRS["topics"] = os.path.join(OUTPUT_DIR, "topics")

for d in DIRS.values():
    os.makedirs(d, exist_ok=True)


# --- ATOMIC WRITE HELPER ---
# Writing directly to the final path means a kill -9 / crash mid-write leaves a
# truncated file that looks "complete" to a naive os.path.exists() check on the
# next run. Write to a sibling temp file and rename (atomic on the same filesystem)
# so a file at its final path is *always* either fully-old or fully-new.
async def atomic_write(path, content, binary=False):
    tmp_path = f"{path}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    mode = 'wb' if binary else 'w'
    if binary:
        async with aiofiles.open(tmp_path, mode) as f:
            await f.write(content)
    else:
        async with aiofiles.open(tmp_path, mode, encoding='utf-8') as f:
            await f.write(content)
    os.replace(tmp_path, path)  # atomic rename, POSIX + Windows (same volume)


# --- CPU BOUND TASKS (Offloaded to Threads) ---
def compute_clean_title(soup):
    """Kiwix's search results show the raw <title> tag, and the site's own titles are
    SEO strings like 'shy | meaning of shy in Longman Dictionary of Contemporary
    English | LDOCE'. We want just 'shy'. Rather than regex-mangling that string
    (fragile -- the pattern differs between dictionary/topic/topic-full templates),
    we read the same headword the page itself displays:
      - dictionary entries always show it in a <span class="HWD"> at the top.
      - topic pages show it in <h1 class="topicpagetitle">Topic: X</h1>.
    Falling back to the original title (truncated at the first '|') covers any
    page template we didn't anticipate.
    """
    hwd = soup.select_one('.HWD')
    if hwd:
        text = hwd.get_text(strip=True)
        if text:
            return text

    h1 = soup.select_one('h1.topicpagetitle')
    if h1:
        text = re.sub(r'^\s*Topic:\s*', '', h1.get_text(strip=True), flags=re.I).strip()
        if text:
            return text

    if soup.title and soup.title.string:
        text = soup.title.get_text(strip=True).split('|')[0].strip()
        if text:
            return text

    return None


# --- KIWIX TABLE OF CONTENTS ---
# Kiwix-desktop's table of contents (Ctrl+M) is built by collecting every <h1>..<h6>
# that has text, in document order, and nesting them by level (it numbers them
# itself: 1, 1.1, 2, 2.1 ...). We want:
#   1 Dictionary of Contemporary English      <- h2
#     1.1 verb                                <- h3
#     1.2 noun
#   2 Business Dictionary
#     ...
# The page's own <h1> headword ("guarantee") would otherwise sit on top as "1.",
# which is pointless since you know which page you're on. Kiwix skips headings
# with no text, so the h1 keeps its tag (and all of the site's h1 styling) but its
# word moves into a data attribute that CSS draws back on screen.
# None of this changes how the page looks.
TOC_MARKER_CLASS = "ldoce-toc"
TOC_STYLE_ID = "ldoce-toc-style-v2"   # bump when the TOC markup changes, so old pages get redone
TOC_CSS = (
    # h1: shows its word from data-word, but has no text of its own for Kiwix to list.
    "h1[data-word]::before{content:attr(data-word);}"
    # h2: sits inside the existing "From Longman ..." line and inherits its look.
    f"h2.{TOC_MARKER_CLASS}{{display:inline;font:inherit;color:inherit;margin:0;padding:0;border:0;}}"
    # h3: an invisible, zero-height jump target at the top of each entry.
    f"h3.{TOC_MARKER_CLASS}{{display:block;height:0;margin:0;padding:0;border:0;"
    "overflow:hidden;font-size:0;line-height:0;}"
)


def _has_class(tag, name):
    classes = tag.get("class") or []
    return name in classes


def _is_toc_node(tag):
    """A dictionary-name line, or a top-level dictionary entry (verb/noun/...)."""
    if getattr(tag, "name", None) != "span":
        return False
    if _has_class(tag, "dictionary_intro"):
        return True
    return _has_class(tag, "Entry") and (_has_class(tag, "ldoceEntry") or _has_class(tag, "bussdictEntry"))


def _entry_label(entry, page_word):
    head = entry.find(lambda t: t.name == "span" and _has_class(t, "Head"))
    pos = hwd = ""
    if head:
        pos_tag = head.find(lambda t: t.name == "span" and _has_class(t, "POS"))
        hwd_tag = head.find(lambda t: t.name == "span" and _has_class(t, "HWD"))
        pos = pos_tag.get_text(" ", strip=True) if pos_tag else ""
        hwd = hwd_tag.get_text(" ", strip=True) if hwd_tag else ""
    if not pos:
        return hwd or page_word or "entry"
    # Normally the entry's headword is just the page's word, so "verb" is enough.
    # If it differs (e.g. a capitalised or related form), name it: "Guarantee (noun)".
    if hwd and page_word and hwd.casefold() != page_word.casefold():
        return f"{hwd} ({pos})"
    return pos


def add_toc_headings(soup):
    """Idempotent, and upgrades pages that got an older version of these headings."""
    h1 = soup.find("h1")
    if h1 and h1.has_attr("data-word"):
        page_word = h1["data-word"]
    else:
        page_word = h1.get_text(" ", strip=True) if h1 else ""

    has_headings = soup.find(class_=TOC_MARKER_CLASS) is not None
    if not has_headings:
        for node in soup.find_all(_is_toc_node):
            if _has_class(node, "dictionary_intro"):
                text = node.get_text(" ", strip=True)
                m = re.match(r"^(From\s+Longman\s+|From\s+)(.+)$", text)
                prefix, name = (m.group(1), m.group(2)) if m else ("", text)
                if not name:
                    continue
                node.clear()
                if prefix:
                    node.append(prefix)
                h2 = soup.new_tag("h2", attrs={"class": TOC_MARKER_CLASS})
                h2.string = name
                node.append(h2)
            else:
                h3 = soup.new_tag("h3", attrs={"class": TOC_MARKER_CLASS})
                h3.string = _entry_label(node, page_word)
                node.insert(0, h3)
            has_headings = True

    if not has_headings:
        return soup  # not a normal entry page (e.g. a topic page): leave it alone

    # Take the headword out of the TOC (see the comment above TOC_CSS).
    if h1 and page_word and not h1.has_attr("data-word"):
        h1["data-word"] = page_word
        h1.clear()

    if soup.head and not soup.head.find("style", id=TOC_STYLE_ID):
        for old in soup.head.find_all("style", id=re.compile(r"^ldoce-toc-style")):
            old.decompose()
        style_tag = soup.new_tag("style", id=TOC_STYLE_ID)
        style_tag.string = TOC_CSS
        soup.head.append(style_tag)
    return soup


def clean_html(soup):
    """Deletes sidebars and injects layout fixes AFTER links have been extracted."""
    junk_selectors = [
        'script', 'noscript', 'form.search_form', '.header_version',
        '.footer', '.right_col', '.column-left', '#stickyslot_placeholder',
        '[id^="ad_"]', '.share_panel', '.browse_panel',
        # The site's cookie-consent ("Consent Management") button. Its script is
        # stripped anyway, so offline it's a dead button stuck to the page corner.
        '[id^="didomi"]',
        # '.right_col' only removes the sidebar's *contents* -- its parent
        # '.responsive_cell2' wrapper is otherwise left behind as an empty
        # shell that still reserves ~33% of the flex row's width, which is
        # what was pushing the centered content off to the left.
        '.responsive_cell2',
        'link[rel="preconnect"]', 'link[rel="preload"]',
        'link[href*="googleapis.com"]', 'link[href*="gstatic.com"]',
        'link[href*="quantserve.com"]', 'link[href*="google-analytics.com"]',
        'link[href*="googletagmanager.com"]'
    ]
    for selector in junk_selectors:
        for tag in soup.select(selector):
            tag.decompose()

    if soup.head:
        if not soup.head.find("meta", charset="utf-8"):
            meta_tag = soup.new_tag("meta", charset="utf-8")
            soup.head.insert(0, meta_tag)

        clean_title = compute_clean_title(soup)
        if clean_title:
            if soup.title:
                soup.title.string = clean_title
            else:
                title_tag = soup.new_tag("title")
                title_tag.string = clean_title
                soup.head.insert(0, title_tag)

        if not soup.head.find("style", string=re.compile("responsive_cell6")):
            style_tag = soup.new_tag("style")
            style_tag.string = ".content { display: flex; justify-content: center; } .responsive_cell6 { float: none; margin: 0 auto; width: 100%; max-width: 850px; padding: 20px; } .search_dictionary_selector { display: none !important; }"
            soup.head.append(style_tag)

    # Re-add a tiny, safe audio-control script *after* every original <script>
    # tag has been stripped above. A single shared Audio object means clicking
    # a new pronunciation button stops whatever clip is currently playing,
    # matching the live site's behaviour, instead of every click layering a
    # brand-new independent Audio() on top of the last one.
    if soup.body and not soup.body.find("script", id="ldoce-audio-player"):
        audio_script = soup.new_tag("script", id="ldoce-audio-player")
        audio_script.string = (
            "function ldocePlay(el){"
            "try{"
            "if(window.__ldoceAudio){window.__ldoceAudio.pause();window.__ldoceAudio.currentTime=0;}"
            "var a=new Audio(el.getAttribute('data-src-mp3'));"
            "window.__ldoceAudio=a;"
            "a.onerror=function(){alert('Apologies, the sound is not available.');};"
            "a.play().catch(function(){alert('Apologies, the sound is not available.');});"
            "}catch(e){}"
            "}"
        )
        soup.body.append(audio_script)

    add_toc_headings(soup)
    return soup


def stringify_and_format(soup):
    html_str = str(soup)
    return "\n".join([line for line in html_str.splitlines() if line.strip()])


# --- PERSISTENT CRAWL STATE ---
def init_db():
    conn = sqlite3.connect(STATE_DB)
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


# --- MAIN SCRAPER ---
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
        self.semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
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

    def get_404_attempts(self, url):
        row = self.db.execute("SELECT attempts FROM asset_404s WHERE url = ?", (url,)).fetchone()
        return row[0] if row else 0

    def bump_404_attempts(self, url):
        self.db.execute(
            "INSERT INTO asset_404s(url, attempts) VALUES (?, 1) "
            "ON CONFLICT(url) DO UPDATE SET attempts = attempts + 1",
            (url,),
        )
        self.db.commit()

    def save_page_state(self, url, status, links):
        # No `await` between these two calls, and asyncio is single-threaded,
        # so this can't interleave with another coroutine's write.
        self.db.execute(
            "INSERT INTO pages(url, status, links) VALUES (?, ?, ?) "
            "ON CONFLICT(url) DO UPDATE SET status=excluded.status, links=excluded.links",
            (url, status, json.dumps(links)),
        )
        self.db.commit()

    async def fetch_with_retry(self, url, expect_text=False):
        """Returns Response object on success, 404 on missing, or None on network failure."""
        for attempt in range(MAX_RETRIES):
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
                if attempt == MAX_RETRIES - 1:
                    print(f"Failed {url} after {MAX_RETRIES} attempts.")
                    return None
                await asyncio.sleep(1.5 ** attempt)

            except Exception:
                if attempt == MAX_RETRIES - 1:
                    print(f"Failed {url} after {MAX_RETRIES} attempts.")
                    return None
                await asyncio.sleep(1.5 ** attempt)
        return None

    def sanitize_filename(self, name):
        name = unquote(name)
        return re.sub(r'[<>:"/\\|?*]', '_', name)

    def get_page_local_path(self, url):
        parsed = urlparse(url)
        path = parsed.path.strip('/')
        path_parts = path.split('/')

        if len(path_parts) >= 2 and path_parts[0] == 'dictionary':
            if path_parts[1] in ['english-spanish', 'english-japanese', 'english-korean', 'japanese-english', 'spanish-english']:
                return None
            name = path_parts[-1]
            if not name:
                return None
            return os.path.join(DIRS['html'], f"{self.sanitize_filename(name)}.html")

        elif len(path_parts) >= 1 and '-topic' in path_parts[0]:
            if len(path_parts) == 1:
                # e.g. /Biology-topic/ or /Biology-topic-full/ -> the topic listing page itself
                name = path_parts[0]
                return os.path.join(DIRS['topics'], f"{self.sanitize_filename(name)}.html")
            else:
                # e.g. /Biology-topic/life-form -> this is a word, not a topic page.
                # Point it at the same dictionary entry file that /dictionary/life-form
                # would use, rather than colliding with Biology-topic.html.
                word = path_parts[-1]
                if not word:
                    return None
                return os.path.join(DIRS['html'], f"{self.sanitize_filename(word)}.html")

        return None

    def get_asset_local_path(self, url, asset_type):
        parsed = urlparse(url)
        filename = os.path.basename(parsed.path)
        if not filename:
            filename = "index.html"
        filename = re.sub(r'[\?#].*$', '', filename)
        return os.path.join(DIRS[asset_type], filename)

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

    async def download_asset(self, url, asset_type):
        """Returns (path_or_url, success). success=False means the caller should
        mark the containing page 'incomplete' so it gets retried next run."""
        if not url.startswith('http'):
            url = urljoin(BASE_URL, url)

        local_path = self.get_asset_local_path(url, asset_type)
        relative_path = f"../{ASSET_SUBPATHS[asset_type]}/{os.path.basename(local_path)}"

        if os.path.exists(local_path):
            self.downloaded_assets.add(url)
            return relative_path, True

        if url in self.downloaded_assets:
            return relative_path, True

        if url in self.failed_this_run:
            return url, False

        response = await self.fetch_with_retry(url)

        if response == 404:
            attempts = self.get_404_attempts(url)
            if attempts < MAX_404_RETRIES:
                # Could be a transient/misconfigured 404 -- give it a few more
                # separate runs before accepting it as genuinely missing.
                self.bump_404_attempts(url)
                self.failed_this_run.add(url)
                return url, False
            self.downloaded_assets.add(url)
            return relative_path, True  # accepted as permanent after enough retries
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
            css_url = urljoin(BASE_URL, css_url)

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
                attempts = self.get_404_attempts(css_url)
                if attempts < MAX_404_RETRIES:
                    self.bump_404_attempts(css_url)
                    self.failed_this_run.add(css_url)
                    return css_url, False
                self.downloaded_assets.add(css_url)
                return relative_css_path, True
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
            target_dir = "fonts" if any(ext in clean_url.lower() for ext in ['.woff', '.ttf', '.eot', '.svg', '.woff2']) else "media"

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
                    attempts = self.get_404_attempts(full_asset_url)
                    if attempts < MAX_404_RETRIES:
                        self.bump_404_attempts(full_asset_url)
                        self.failed_this_run.add(full_asset_url)
                        css_complete = False
                        continue
                    self.downloaded_assets.add(full_asset_url)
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
            logo_link['href'] = os.path.relpath(os.path.join(OUTPUT_DIR, "index.html"), current_dir)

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
                a['href'] = os.path.relpath(target_local_path, current_dir)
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

        self.save_page_state(url, "complete" if page_complete else "incomplete", discovered_links)


async def write_welcome_page():
    """(Re)writes source/index.html. Every scraped page's logo links back here, and
    zimwriterfs' --welcome flag needs a real file at the root of the source tree --
    previously nothing ever created this file, so the logo link was dead."""
    logo_rel = None
    for candidate in ("media/logo.svg", "media/logo_smartphone.svg"):
        if os.path.exists(os.path.join(OUTPUT_DIR, candidate)):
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
    await atomic_write(os.path.join(OUTPUT_DIR, "index.html"), html, binary=False)


async def worker(name, queue, scraper):
    while True:
        url = await queue.get()
        try:
            await scraper.process_page(url, queue)
        except Exception as e:
            print(f"Worker {name} exception on {url}: {e}")
        finally:
            queue.task_done()


async def main():
    if not os.path.exists(WORDLIST_FILE):
        with open(WORDLIST_FILE, 'w') as f:
            f.write("hello\nmango\ndeposit\nset\n")
            print(f"Created dummy '{WORDLIST_FILE}'. Add your 250k words here.")

    conn = init_db()
    pages_state = load_state(conn)
    print(f"Loaded {len(pages_state)} previously-seen pages from {STATE_DB}.")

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

    workers = []
    for i in range(MAX_CONCURRENT_REQUESTS):
        task = asyncio.create_task(worker(f'w-{i}', queue, scraper))
        workers.append(task)

    print(f"Seeding queue from {WORDLIST_FILE}...")
    async with aiofiles.open(WORDLIST_FILE, 'r', encoding='utf-8') as f:
        async for line in f:
            word = line.strip()
            if word:
                url = f"{BASE_URL}/dictionary/{word}"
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


# Leftovers from the live site that older scrapes kept, and that the
# post-processing pass below removes from pages already on disk.
LEFTOVER_SELECTORS = ['[id^="didomi"]']
LEFTOVER_MARKERS = ['didomi']   # cheap text check: is any leftover possibly in this file?


def _postprocess_file(path):
    """Brings one already-scraped page up to date: removes site leftovers and adds
    the TOC headings. Returns True if the file was changed. Runs in a worker process."""
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    needs_toc = TOC_STYLE_ID not in html and "/topics/" not in path.replace(os.sep, "/")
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

    tmp_path = f"{path}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(stringify_and_format(soup))
    os.replace(tmp_path, path)
    return True


def postprocess_existing_pages():
    """Updates pages scraped by older versions of this script: adds TOC headings and
    removes the consent button. Offline, idempotent, and fast on re-runs
    (up-to-date files are skipped without parsing)."""
    from concurrent.futures import ProcessPoolExecutor

    paths = []
    for folder in (DIRS["html"], DIRS["topics"]):
        paths += [os.path.join(folder, n) for n in os.listdir(folder)
                  if n.endswith(".html") and ".tmp-" not in n]
    print(f"Updating {len(paths)} already-scraped pages (TOC headings, leftover cleanup) ...")
    changed = 0
    with ProcessPoolExecutor() as pool:
        for i, did_change in enumerate(pool.map(_postprocess_file, paths, chunksize=64), 1):
            changed += did_change
            if i % 5000 == 0:
                print(f"  {i}/{len(paths)} checked, {changed} updated")
    print(f"Done: {changed} pages updated, {len(paths) - changed} already up to date.")


if __name__ == "__main__":
    import sys
    if "--postprocess" in sys.argv or "--add-toc" in sys.argv:   # --add-toc: old name
        postprocess_existing_pages()
    else:
        asyncio.run(main())

"""Turning a page from the live site into a clean offline page.

Pure functions on a BeautifulSoup tree -- no network, no files -- so they're
shared by the scraper (new pages) and the post-processing pass (old pages).
"""
import re

from .toc import add_toc_headings

JUNK_SELECTORS = [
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

LAYOUT_CSS = (
    ".content { display: flex; justify-content: center; } "
    ".responsive_cell6 { float: none; margin: 0 auto; width: 100%; max-width: 850px; padding: 20px; } "
    ".search_dictionary_selector { display: none !important; }"
)

# Re-added *after* every original <script> tag has been stripped. A single shared
# Audio object means clicking a new pronunciation button stops whatever clip is
# currently playing, matching the live site's behaviour, instead of every click
# layering a brand-new independent Audio() on top of the last one.
AUDIO_PLAYER_JS = (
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


def clean_html(soup):
    """Deletes sidebars and injects layout fixes. Call it AFTER links have been extracted."""
    for selector in JUNK_SELECTORS:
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
            style_tag.string = LAYOUT_CSS
            soup.head.append(style_tag)

    if soup.body and not soup.body.find("script", id="ldoce-audio-player"):
        audio_script = soup.new_tag("script", id="ldoce-audio-player")
        audio_script.string = AUDIO_PLAYER_JS
        soup.body.append(audio_script)

    add_toc_headings(soup)
    return soup


def stringify_and_format(soup):
    html_str = str(soup)
    return "\n".join([line for line in html_str.splitlines() if line.strip()])

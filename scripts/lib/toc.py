"""Headings for Kiwix's table of contents (Ctrl+M).

Kiwix-desktop builds that panel by collecting every <h1>..<h6> that has text,
in document order, and nesting them by level (it numbers them itself:
1, 1.1, 2, 2.1 ...). We want:

    1 Dictionary of Contemporary English      <- h2
      1.1 verb                                <- h3
      1.2 noun
    2 Business Dictionary
      ...

The page's big <h1> title ("guarantee") is removed: it would sit on top of the
list as "1.", which is pointless since you know which page you're on, and it
only repeats the headword shown at the start of every entry (and in the tab).
Apart from that title, none of this changes how the page looks.
"""
import re

TOC_MARKER_CLASS = "ldoce-toc"
TOC_STYLE_ID = "ldoce-toc-style-v3"   # bump when the TOC markup changes, so old pages get redone
TOC_CSS = (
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

    # Drop the big page title (see the module docstring). This also removes the
    # empty CSS-drawn title that an earlier version of this project left.
    for title in soup.find_all("h1", class_="pagetitle"):
        title.decompose()

    if soup.head and not soup.head.find("style", id=TOC_STYLE_ID):
        for old in soup.head.find_all("style", id=re.compile(r"^ldoce-toc-style")):
            old.decompose()
        style_tag = soup.new_tag("style", id=TOC_STYLE_ID)
        style_tag.string = TOC_CSS
        soup.head.append(style_tag)
    return soup

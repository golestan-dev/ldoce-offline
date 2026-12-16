"""Paths and settings shared by every part of the project."""
import os

# Everything is resolved from the project folder (two levels up from this file:
# scripts/lib/config.py), so the scripts work from any directory.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BASE_URL = "https://www.ldoceonline.com"

# source/ holds the scraped site and nothing else: the ZIM builder packs every
# (non-hidden) file in it, so bookkeeping lives elsewhere.
SOURCE_DIR = os.path.join(PROJECT_ROOT, "source")
STATE_DIR = os.path.join(PROJECT_ROOT, "state")
DIST_DIR = os.path.join(PROJECT_ROOT, "dist")

WORDLIST_FILE = os.path.join(PROJECT_ROOT, "wordlist.txt")
ICON_FILE = os.path.join(PROJECT_ROOT, "assets", "icon48.png")

STATE_DB = os.path.join(STATE_DIR, "crawl_state.db")
# Where older versions kept the database; moved to STATE_DB automatically.
LEGACY_STATE_DB = os.path.join(SOURCE_DIR, "crawl_state.db")

MAX_CONCURRENT_REQUESTS = 50
MAX_RETRIES = 3
MAX_404_RETRIES = 3  # how many separate *runs* a 404 gets re-checked before we accept it as permanent

# Every asset "type" maps to a directory *relative to SOURCE_DIR*. Audio is split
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

DIRS = {key: os.path.join(SOURCE_DIR, sub) for key, sub in ASSET_SUBPATHS.items()}
DIRS["html"] = os.path.join(SOURCE_DIR, "dictionary")
DIRS["topics"] = os.path.join(SOURCE_DIR, "topics")

# --- ZIM metadata ---
# Naming follows https://wiki.openzim.org/wiki/Content_team/ZIM_Naming_Convention
ZIM_NAME = "ldoceonline.com_en_all"
ZIM_TITLE = "Longman Dictionary"
ZIM_DESCRIPTION = "Offline mirror of ldoceonline.com"
ZIM_LANGUAGE = "eng"
ZIM_CREATOR = "Pearson / Longman"
ZIM_PUBLISHER = "Personal use build"


def ensure_source_dirs():
    for d in DIRS.values():
        os.makedirs(d, exist_ok=True)

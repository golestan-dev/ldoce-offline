#!/usr/bin/env bash
# Usage:
#   ./build.sh source   scrape ldoceonline.com into source/ (resumable -- safe to re-run)
#   ./build.sh zim       package source/ into dist/ldoce_YYYY-MM.zim for Kiwix
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

SOURCE_DIR="source"
DIST_DIR="dist"
# See: "https://wiki.openzim.org/wiki/Content_team/ZIM_Naming_Convention"
ZIM_META_NAME="ldoceonline.com_en_all"
ZIM_FILE_NAME="${ZIM_META_NAME}_$(date +%Y-%m).zim"

# The ZIM's 48x48 icon lives in the repo, so the build never depends on what the
# scrape happened to download. zimwriterfs can only use files inside $SOURCE_DIR,
# so it's copied in for the build and removed again afterwards.
ICON_SRC="assets/icon48.png"
ICON_PNG="$SOURCE_DIR/icon48.png"
VENV_DIR=".venv"
REQUIREMENTS_FILE="requirements.txt"

# zimwriterfs packs *everything* under $SOURCE_DIR. These files live there but
# aren't dictionary content, so they're moved aside while it runs:
#   .gitignore               our own git bookkeeping
#   crawl_state.db           the crawl's resume database -- the one file that
#                            can't be rebuilt without re-scraping
#   crawl_state.db-wal/-shm  SQLite's companion files; normally gone after a clean
#                            exit, but left behind if the scraper was killed. They
#                            must always travel with the database.
# The stash is inside the project (not /tmp) so a crash or reboot mid-build can't
# lose the database; the next run of this script puts everything back.
STASH_DIR=".build-stash"
STASHED_FILES=(".gitignore" "crawl_state.db" "crawl_state.db-wal" "crawl_state.db-shm")

usage() {
    echo "Usage: $0 {source|zim}"
    echo
    echo "  source   Scrape ldoceonline.com into $SOURCE_DIR/ (resumable, safe to re-run)"
    echo "  zim      Build $DIST_DIR/$ZIM_NAME from $SOURCE_DIR/ using zimwriterfs"
    exit 1
}

require_tool() {
    command -v "$1" >/dev/null 2>&1 || {
        echo "Required tool '$1' not found. Install it and re-run (e.g. 'sudo apt install $2')." >&2
        exit 1
    }
}

# Idempotent: creates .venv/ only if it doesn't exist yet, and `pip install` is a
# no-op if requirements.txt hasn't changed since the last run -- safe to call on
# every invocation.
ensure_venv() {
    if [ ! -d "$VENV_DIR" ]; then
        echo "==> Creating virtual environment in $VENV_DIR/ ..."
        python3 -m venv "$VENV_DIR"
    fi
    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"
    echo "==> Installing dependencies from $REQUIREMENTS_FILE ..."
    pip install -r "$REQUIREMENTS_FILE"
}

# Moves whichever of STASHED_FILES exist out of $SOURCE_DIR. Same filesystem,
# so each move is an instant rename, not a copy.
stash_files() {
    mkdir -p "$STASH_DIR"
    local f
    for f in "${STASHED_FILES[@]}"; do
        if [ -e "$SOURCE_DIR/$f" ]; then
            mv "$SOURCE_DIR/$f" "$STASH_DIR/$f"
        fi
    done
}

# Puts stashed files back. Called when a build ends (however it ends) and at the
# start of every command, which recovers from a build that was killed outright
# (power cut, kill -9) before it could clean up. Never overwrites anything.
restore_stash() {
    [ -d "$STASH_DIR" ] || return 0
    local f
    for f in "${STASHED_FILES[@]}"; do
        [ -e "$STASH_DIR/$f" ] || continue
        if [ -e "$SOURCE_DIR/$f" ]; then
            echo "Both $STASH_DIR/$f and $SOURCE_DIR/$f exist -- not overwriting either." >&2
            echo "Keep the right one (the stashed crawl_state.db is normally the real one) and re-run." >&2
            return 1
        fi
        mv "$STASH_DIR/$f" "$SOURCE_DIR/$f"
    done
    rmdir "$STASH_DIR" 2>/dev/null || true
}

cmd_source() {
    require_tool python3 python3
    restore_stash
    ensure_venv
    mkdir -p "$SOURCE_DIR"
    [ -f "$SOURCE_DIR/.gitignore" ] || echo "*" > "$SOURCE_DIR/.gitignore"
    echo "==> Scraping into $SOURCE_DIR/ ..."
    python3 main.py
}

cmd_zim() {
    # Check everything up front, before doing any work.
    require_tool zimwriterfs zim-tools
    require_tool python3 python3
    [ -f "$ICON_SRC" ] || {
        echo "$ICON_SRC is missing -- the ZIM needs a 48x48 PNG icon there." >&2
        exit 1
    }
    restore_stash
    [ -f "$SOURCE_DIR/index.html" ] || {
        echo "$SOURCE_DIR/index.html is missing -- the scrape didn't finish. Run '$0 source' again." >&2
        exit 1
    }

    mkdir -p "$DIST_DIR"
    [ -f "$DIST_DIR/.gitignore" ] || echo "*" > "$DIST_DIR/.gitignore"

    echo "==> Removing any stray partial-write leftovers..."
    find "$SOURCE_DIR" -name '*.tmp-*' -delete

    # Bring pages scraped by older versions of main.py up to date (Kiwix Ctrl+M
    # headings, no consent button, no page title). Offline, and skips pages that
    # are already done, so it's quick on re-runs.
    ensure_venv
    python3 main.py --postprocess

    # Set the cleanup BEFORE moving anything, so a failure at any later point
    # (including halfway through the moves) still puts everything back.
    trap 'rm -f "$ICON_PNG"; restore_stash' EXIT
    cp "$ICON_SRC" "$ICON_PNG"
    stash_files

    # zim-tools renamed --favicon to --illustration at some point (ZIM files can now
    # carry multiple icon sizes). Detect which one this install supports instead of
    # hardcoding a flag that might not exist on the user's version.
    # The path is relative to $SOURCE_DIR, without a leading slash.
    local help_text icon_flag icon_path
    icon_path="${ICON_PNG#"$SOURCE_DIR"/}"
    help_text="$(zimwriterfs --help 2>&1 || true)"
    if echo "$help_text" | grep -q -- "--illustration"; then
        icon_flag="--illustration=$icon_path"
    else
        icon_flag="--favicon=$icon_path"
    fi

    echo "==> Running zimwriterfs..."
    zimwriterfs \
        --welcome="index.html" \
        "$icon_flag" \
        --language=eng \
        --title="Longman Dictionary" \
        --description="Offline mirror of ldoceonline.com" \
        --creator="Pearson / Longman" \
        --publisher="Personal use build" \
        --name="$ZIM_META_NAME" \
        "$SOURCE_DIR" \
        "$DIST_DIR/$ZIM_FILE_NAME"

    echo "==> Done: $DIST_DIR/$ZIM_FILE_NAME"
}

case "${1:-}" in
    source) cmd_source ;;
    zim) cmd_zim ;;
    *) usage ;;
esac

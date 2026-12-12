#!/usr/bin/env bash
# Usage:
#   ./build.sh source   scrape ldoceonline.com into source/ (resumable -- safe to re-run)
#   ./build.sh zim       package source/ into dist/ldoce.zim for Kiwix
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

SOURCE_DIR="source"
DIST_DIR="dist"
ZIM_NAME="ldoce.zim"
ICON_PNG="$SOURCE_DIR/icon48.png"
VENV_DIR=".venv"
REQUIREMENTS_FILE="requirements.txt"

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
# every invocation of `./build.sh source`.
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

cmd_source() {
    require_tool python3 python3
    ensure_venv
    mkdir -p "$SOURCE_DIR" 
    [ -f "$SOURCE_DIR/.gitignore" ] || echo "*" > "$SOURCE_DIR/.gitignore"
    echo "==> Scraping into $SOURCE_DIR/ ..."
    python3 main.py
}

cmd_zim() {
    require_tool zimwriterfs zim-tools
    require_tool convert imagemagick

    [ -f "$SOURCE_DIR/index.html" ] || {
        echo "$SOURCE_DIR/index.html is missing -- the scrape didn't finish. Run '$0 source' again." >&2
        exit 1
    }

    mkdir -p "$DIST_DIR"
    [ -f "$DIST_DIR/.gitignore" ] || echo "*" > "$DIST_DIR/.gitignore"

    echo "==> Removing any stray partial-write leftovers..."
    find "$SOURCE_DIR" -name '*.tmp-*' -delete

    # Pages scraped before the table-of-contents feature existed don't have the
    # extra headings Kiwix needs for its Ctrl+M panel. This pass is offline and
    # skips pages that already have them, so it's quick on re-runs.
    require_tool python3 python3
    ensure_venv
    python3 main.py --add-toc

    echo "==> Building the 48x48 icon..."
    if [ -f "$SOURCE_DIR/media/logo.svg" ]; then
        convert -background none -resize 48x48 "$SOURCE_DIR/media/logo.svg" "$ICON_PNG"
    elif [ -f "$SOURCE_DIR/media/favicon.ico" ]; then
        convert "$SOURCE_DIR/media/favicon.ico[0]" -resize 48x48 "$ICON_PNG"
    else
        echo "No logo.svg or favicon.ico under $SOURCE_DIR/media/ -- did the scrape finish?" >&2
        exit 1
    fi


    # zimwriterfs bundles *everything* directly under $SOURCE_DIR, including our own
    # .gitignore -- which has no business inside the public ZIM. Rather than copying
    # the whole (potentially huge) tree just to drop one file, move it out of the way
    # and guarantee it's put back, even if zimwriterfs fails, via a trap.
    gitignore_backup="$(mktemp)"
    state_backup="$(mktemp)"
    mv "$SOURCE_DIR/.gitignore" "$gitignore_backup"
    mv "$SOURCE_DIR/crawl_state.db" "$state_backup"
    trap '{ mv "$gitignore_backup" "$SOURCE_DIR/.gitignore"
    	    mv "$state_backup" "$SOURCE_DIR/crawl_state.db"
	    rm -f "$ICON_PNG" 
	}' EXIT

    # zim-tools renamed --favicon to --illustration at some point (ZIM files can now
    # carry multiple icon sizes). Detect which one this install supports instead of
    # hardcoding a flag that might not exist on the user's version.
    local help_text icon_flag
    help_text="$(zimwriterfs --help 2>&1 || true)"
    if echo "$help_text" | grep -q -- "--illustration"; then
        icon_flag="--illustration=${ICON_PNG/#$SOURCE_DIR/""}"
    else
        icon_flag="--favicon=${ICON_PNG/#$SOURCE_DIR/""}"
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
        --name="ldoce" \
        "$SOURCE_DIR" \
        "$DIST_DIR/$ZIM_NAME"

    echo "==> Done: $DIST_DIR/$ZIM_NAME"
}

case "${1:-}" in
    source) cmd_source ;;
    zim) cmd_zim ;;
    *) usage ;;
esac

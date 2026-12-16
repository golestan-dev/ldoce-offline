# Builds an offline copy of ldoceonline.com for Kiwix.  Run `make` to see the recipes.
#
# The first recipe you run creates .venv/ and installs requirements.txt into it;
# that happens again automatically whenever requirements.txt changes.

.DEFAULT_GOAL := help

# The Python used to create .venv/ (override with: make PYTHON=python3.12 ...).
PYTHON ?= python3
VENV   := .venv
VPY    := $(VENV)/bin/python
# Stamp file: if it's newer than requirements.txt, there's nothing to install.
DEPS   := $(VENV)/.installed
PORT   ?= 8000

.PHONY: help setup scrape postprocess zim all check status serve clean clean-zim distclean

help: ## show this list
	@echo "Usage: make <recipe>"
	@echo
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*## "} {printf "  make %-12s %s\n", $$1, $$2}'

$(DEPS): requirements.txt
	@$(PYTHON) -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
		|| { echo "Python 3.11 or newer is needed (libzim requires it). Try: make PYTHON=python3.12 ..."; exit 1; }
	@test -x $(VPY) || { echo "Creating $(VENV)/ ..."; $(PYTHON) -m venv $(VENV); }
	$(VPY) -m pip install -r requirements.txt
	@touch $@

setup: $(DEPS) ## create .venv/ and install dependencies (the other recipes do this for you)

scrape: $(DEPS) ## crawl ldoceonline.com into source/ (safe to stop with Ctrl+C and re-run)
	$(VPY) scripts/scrape.py

postprocess: $(DEPS) ## bring pages scraped by older versions up to date (offline)
	$(VPY) scripts/postprocess.py

zim: postprocess ## build dist/ldoceonline.com_en_all_YYYY-MM.zim from source/
	$(VPY) scripts/build_zim.py

all: $(DEPS) ## scrape, then build the ZIM
	$(MAKE) scrape
	$(MAKE) zim

check: $(DEPS) ## verify the newest ZIM in dist/ (or a specific one: make check ZIM=path)
	$(VPY) scripts/check_zim.py $(ZIM)

status: ## show crawl progress and what's been built (changes nothing)
	@$(PYTHON) scripts/status.py

serve: ## browse source/ in a web browser at http://localhost:8000, without Kiwix
	$(PYTHON) -m http.server --directory source $(PORT)

clean: ## delete temp files from interrupted runs and Python caches (keeps everything else)
	@if [ -d source ]; then find source -name '*.tmp-*' -delete; fi
	rm -f dist/*.partial
	find scripts -name __pycache__ -type d -prune -exec rm -rf {} +

clean-zim: ## delete the built ZIMs in dist/
	rm -rf dist

distclean: clean clean-zim ## also delete .venv/ -- never touches the scrape (source/, state/)
	rm -rf $(VENV)


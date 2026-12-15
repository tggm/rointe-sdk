# Day to day:   make check      (pre-commit on all files + pytest)
# Releasing:    make release    (check, clean build, verify, then upload to PyPI)
# Run `make help` for the full list.

# CI overrides this with `make check PYTHON=python`.
PYTHON ?= .venv/bin/python

.PHONY: help install-dev lint test check version clean build release clean-tree

help:
	@echo "make install-dev  create .venv, install dev requirements and git hooks"
	@echo "make lint         run all pre-commit hooks on every file"
	@echo "make test         run pytest"
	@echo "make check        lint + test"
	@echo "make version      check the version is the same everywhere and in CHANGELOG.MD"
	@echo "make build        check, then build a fresh sdist and wheel into dist/"
	@echo "make release      build, then upload dist/ to PyPI with twine"

install-dev:
	test -d .venv || python3 -m venv .venv
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -r requirements-dev.txt build
	$(PYTHON) -m pre_commit install

lint:
	$(PYTHON) -m pre_commit run --all-files

test:
	$(PYTHON) -m pytest

check: lint test

version:
	$(PYTHON) scripts/check_release.py

clean:
	rm -rf build dist *.egg-info

build: check version clean
	$(PYTHON) -m build
	$(PYTHON) -m twine check --strict dist/*
	$(PYTHON) scripts/check_release.py --dist dist

clean-tree:
	@test -z "$$(git status --porcelain)" || { echo "ERROR: commit or stash your changes first"; git status --short; exit 1; }

release: clean-tree build
	@echo "About to upload to PyPI:"; ls -1 dist
	@printf "Type 'yes' to upload: "; read answer; test "$$answer" = "yes" || { echo "Aborted"; exit 1; }
	$(PYTHON) -m twine upload -r pypi dist/*
	@echo "Done. Consider tagging: git tag v$$($(PYTHON) -c 'import rointesdk; print(rointesdk.__version__)') && git push --tags"

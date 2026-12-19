# Contributing

Use a virtual environment and a supported Django and Python combination. Tests use synthetic inputs and do not require API credentials.

## Source checks

Provide `AVATCADO_PYTHON_WHEEL` and its reviewed `AVATCADO_PYTHON_SHA256`, or set `AVATCADO_PYTHON_REVISION` to a reviewed 40-character lowercase public commit from the official Python SDK repository. Supply one source. Branches, unpinned versions and arbitrary download URLs are rejected.

```sh
python -m pip install --upgrade pip build hatchling "httpx>=0.27,<1"
python -m scripts.verify --django 6.1 --development
```

The development lane may use an explicitly verified prerelease development build. It verifies installed SDK bytes, runs the source tests and produces no release artifact. It never silently selects a distribution with a matching version from a package registry.

For interactive development install Django, the verified wheel and the quality tools in the same environment. Use the URL-free wheel path that was independently verified.

```sh
python -m pip install "Django==6.1.*" django-stubs coverage ruff mypy twine
python -m pip install --no-index --no-deps "$AVATCADO_PYTHON_WHEEL"
python -I scripts/sdk.py "$AVATCADO_PYTHON_WHEEL" "$AVATCADO_PYTHON_SHA256" --development
PYTHONPATH=src python -m coverage run -m django test tests --settings=tests.settings
python -m coverage report
ruff format --check .
ruff check .
mypy src scripts examples
PYTHONPATH=src python examples/checkout.py
```

Use `5.2` or `6.0` in place of `6.1` for the other supported series. Add a failing test before changing a field, validator or client setting. Verify malformed input, negative answers and temporary failures separately.

## Release checks

```sh
python -m scripts.verify --django 6.1 --output dist
python -m twine check --strict dist/*
```

This lane requires a compatible Python SDK release artifact. It builds the integration wheel and source distribution, checks their contents, installs each in a fresh consumer through the dependency resolver, verifies imported SDK bytes and runs the required suite and example. It also checks that a damaged wheel is rejected. Use repeatable `--wheelhouse` paths to provide all dependencies offline. Choose an empty output location for each run.

Public CI can verify candidates without staging or publishing credentials. A protected process must approve the exact package digests, candidate revision and intended staging revision before promotion. Verify installed registry packages after publication. If any check fails, stop promotion and investigate.

The first release establishes the public compatibility baseline. Follow semantic versioning. Breaking changes require a minor release before 1.0 and a major release afterwards. Announce deprecations, replacements and migration steps at least one minor release before removal in the next breaking release. Urgent security changes may require an advisory and shorter transition.

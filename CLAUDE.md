# Project Rules

## Environment
- Always run tests with `uv run python -m pytest` — never bare `python -m pytest`. For the full suite add `-n auto` (pytest-xdist, one worker per CPU; about 90 s here instead of 8 to 12 minutes); a targeted run of a few files stays serial, which keeps `pdb` and `-s` usable. Runtime deps (fastapi, httpx) are declared in `[project].dependencies`; pytest is in `[dependency-groups] dev` in pyproject.toml. uv resolves both for the project environment. The system/conda Python may not have them.
- Never use bare `pip install`. Use `uv pip install` for deps or `uv tool install` for CLI tools.
- Run `uv lock` only with uv 0.13 or newer (CI pins uv 0.13.6 in `.github/requirements/ci-uv.txt`). An older uv (0.10.2) rewrites the lock revision and markers, and CI then fails `uv lock --check`. `uv run` with the older uv does not rewrite the lock.

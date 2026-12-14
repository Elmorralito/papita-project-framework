# Minimal App backend

FastAPI service on `papita-platform` 0.1.0, laid out in four layers
(`domain`, `application`, `infrastructure`, `presentation`); `tests/test_architecture.py`
keeps the imports pointing inward.

```bash
poetry install --with dev
poetry run pytest
poetry run ruff check . && poetry run ruff format --check . && poetry run mypy
```

The container runs `minimal-app api`.
After changing dependencies, run `poetry lock` and `../scripts/export-requirements.sh`; the
image installs only from the exported, hash-pinned requirements.

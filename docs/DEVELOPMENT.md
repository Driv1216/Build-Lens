# Development

Set `BUILDLENS_TEST_ADMIN_URL` to a disposable PostgreSQL server with pgvector. Tests create and drop their own
databases on it.

```sh
cd backend
PYTHONPATH=src uv run --no-sync pytest
uv run --no-sync ruff check .
uv run --no-sync mypy
```

```sh
cd frontend
npm test
npm run lint
npm run smoke
```

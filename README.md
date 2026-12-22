# researcher

A lightweight scheduled metadata sync and deduplication utility.

A GitHub Actions workflow runs on a schedule (every 30 minutes) and can also be started manually. Each run refreshes a compact index of opaque SHA-256 identifiers stored in [`data/index.json`](data/index.json), which is used to detect and skip entries that have already been indexed.

## Index format

```json
{
  "updated_at": "2026-01-01T00:00:00Z",
  "total_indexed": 2,
  "entries": [
    "<sha256>",
    "<sha256>"
  ]
}
```

## Configuration

Runtime configuration is supplied through the repository Actions secret `SYNC_CONFIG`. If it is not set, the sync exits without making changes.

## Local usage

Requires only Python 3 and its standard library:

```bash
python3 sync.py
```

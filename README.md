# Alloggiati Archive worker

Small Python worker boundary for the official Alloggiati Web Service.

- `alloggiati_worker.adapter` requires HTTPS, bounded timeouts and response sizes, and never stores credentials or raw SOAP.
- `alloggiati_worker.soap` parses synthetic SOAP responses while rejecting DTDs, entities and external references.
- `alloggiati_worker.dates` rejects dates outside the 30 complete days before the current day.
- `alloggiati_worker.archive` writes deterministic PDF, manifest and SHA-256 sidecars atomically and idempotently.

Tests use only the pinned synthetic contract fixtures in `contracts/fixtures/soap/`. No live endpoint or credentials are used.

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

# Alloggiati Archive worker

Small Python worker boundary for the official Alloggiati Web Service.

- `alloggiati_worker.adapter` requires HTTPS, bounded timeouts and response sizes, and never stores credentials or raw SOAP.
- `alloggiati_worker.soap` parses the documented service responses (`esito`, `ErroreCod`, `ErroreDes`, `ErroreDettaglio`; `Tabella` CSV with its `IDAPP;...` header) while rejecting DTDs, entities and external references.
- `alloggiati_worker.dates` rejects dates outside the 30 complete days before the current day.
- `alloggiati_worker.archive` writes deterministic PDF, manifest and SHA-256 sidecars atomically and idempotently.

Requests follow the published operation contracts: `GenerateToken` takes `Utente`,
`Password` and `WsKey`; `Authentication_Test`, `Tabella` and `Ricevuta` take
`Utente` and `token`; `Ricevuta` takes `Data` as `YYYY-MM-DDT00:00:00` and returns
the PDF beside `RicevutaResult`. The device-code matrix is a browser-login input and
is never sent to the service or stored.

## Local checks

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

Tests use the pinned contract fixtures in `contracts/fixtures/soap/`, including four
payloads captured from the live service with synthetic values. The default run never
contacts the portal.

## Live portal check

`tests/test_portal_live.py` downloads the receipts of the last 30 complete days
through the official service, writes them with `ArchiveWriter` and asserts that at
least one PDF arrived. It is skipped unless a local secret file is filled in:

```sh
cp .env.portal.test.example .env.portal.test   # git-ignored
$EDITOR .env.portal.test                       # Utente, Password, WSKEY
python -m pytest -q tests/test_portal_live.py -s
```
Run exactly this command from `worker/`: `python -m pytest -q tests/test_portal_live.py -s`.

SOAP faults, `<ErroreDettaglio>`, `<esito>false</esito>` and missing result elements
raise `ServiceError`/`SoapParseError`; credentials, request fields, response payloads
and PDF bytes render as `<redacted>` in logs and tracebacks.

The WSKEY is generated in the authenticated portal area; the device-code matrix is
not part of the file. Output goes to `.live-archive/` (git-ignored) with one PDF,
manifest and SHA-256 sidecar per receipt; bytes that are not a PDF are never archived.

## Internal dispatch service

Run `python -m alloggiati_worker.service` with `WORKER_SHARED_TOKEN`, `ARCHIVE_ROOT`
and `ALLOGGIATI_VAULT_ROOT` configured. It exposes `/health` and accepts the contract
request at `/internal/v1/receipt-jobs`; portal credentials are loaded only from the
referenced, mounted vault file.

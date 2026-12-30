# target-acumatica

`target-acumatica` is a Singer target for **Acumatica**, built with the [Hotglue Singer SDK](https://github.com/hotgluexyz/HotglueSingerSDK) (`TargetHotglue`, HTTP sinks, SDK authenticators).

This project was generated from the Hotglue target cookiecutter with:

| Option | Value |
|--------|--------|
| `auth_method` | `OAuth2` |
| `sinks` | `Fallback | record` |
| `api_url` | required site URL; entity base is `{api_url}/entity/Default/{version}` |

## Project layout

| Path | Role |
|------|------|
| `target_acumatica/target.py` | `TargetAcumatica` — config schema, `SINK_TYPES`, optional `default_sink_class` and `access_token_support` |
| `target_acumatica/client.py` | `AcumaticaSink` base class, `RecordSink` / `BatchSink` stubs, `authenticator` |
| `target_acumatica/sinks.py` | Per-stream sink classes (`FallbackSink` or named `*Sink` classes) |
| `target_acumatica/auth.py` | Present only when generated with **OAuth2** (removed by cookiecutter hook otherwise) |
| `.secrets/config.json` | Sample config matching your `auth_method` |

## Configuration

Settings are defined in `config_jsonschema` on `TargetAcumatica` in `target_acumatica/target.py`.
For this project (**OAuth2**), config includes: `api_url`, `client_id`, `client_secret`, `refresh_token`, and optional `access_token` / `expires_in`.

Optional settings:

| Setting | Default | Description |
|---------|---------|-------------|
| `endpoint_version` | newest on the instance | `Default` contract version to use, such as `24.200.001`. Pin it so an Acumatica upgrade cannot change field names. |
| `branch` | the user's default branch | Branch ID sent as the `PX-CbApiBranch` header, so new documents belong to that branch. |

A stored `access_token` is reused while it has more than two minutes left, so a run refreshes only when the token is about to expire. Acumatica refresh tokens are single-use: when any holder of a shared refresh token refreshes, every other copy stops working. Reusing the access token only delays that rotation, so save the new tokens back wherever the old ones came from.

Inspect the live schema:

```bash
target-acumatica --about
target-acumatica --about --format=markdown
```

Local secrets: edit `.secrets/config.json` (shape matches `auth_method` above).

## Authentication

| `auth_method` | Implementation |
|---------------|----------------|
| **OAuth2** | `AcumaticaAuthenticator` in `auth.py`; `TargetAcumatica.access_token_support()` returns the authenticator class and `{api_url}/identity/connect/token`. |
| **Bearer Token** | `BearerTokenAuthenticator` in `client.py` |
| **Basic Auth** | `BasicAuthenticator` with `username` / `password` |
| **API Key** | `ApiAuthenticator` with configurable header name/prefix |

HTTP calls use `{api_url}/entity/Default/{version}`, where `version` is `endpoint_version` when set, else the newest `Default` contract published at `{api_url}/entity`.

## Sinks

| Stream | Acumatica entity | Use | Lines matched on update by |
|--------|------------------|-----|----------------------------|
| `Bill` | `Bill` | Bills (Type `INV`) and vendor credits (Type `ADR`, Debit Adj.) | `InventoryID`, `TransactionDescription` |
| `CashPurchase` | `CashPurchase` | Card spend paid from a cash account, such as a card clearing account (Type `QCK`) | `Inventory`, `TransactionDescription` |
| `Check` | `Check` | Vendor payments (Type `CHK`), and vendor credits applied to bills (Type `ADR`, named by the credit's `ReferenceNbr`). Each line applies the document to a released bill or credit | `DocType` id, `ReferenceNbr` |

A `Check` line can name its bill or credit by `BillId` (its Acumatica id, such as from an earlier job's Bill snapshot) or `BillExternalId` (the `externalId` of a `Bill` written earlier in the same job) instead of `DocType` and `ReferenceNbr`. The record can name the credit it applies the same way. The sink reads the bill to fill in `DocType` and `ReferenceNbr`, and fails the record when the bill is not in Acumatica yet. Acumatica only offers a bill to a new payment once it is released and has no other unreleased application.

Records without an `id` are created with `PUT`; records with one are updated with `PATCH`. On update, `Type` is dropped, because it cannot change after creation. Each detail line without an `id` takes the id of the existing line it matches, so a re-sync updates lines instead of adding copies. Only the match fields the payload line sets are compared.

Any other stream goes to `FallbackSink`, which writes to the Acumatica entity with the stream's name and has no update handling.

Shared HTTP behavior lives in `client.py` (`AcumaticaRecordSink` / `AcumaticaBatchSink` as generated).

## Usage

```bash
target-acumatica --version
target-acumatica --help
tap-smoke-test | target-acumatica --config /path/to/config.json
```

## Developer setup

Prerequisites: Python 3.10+, [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
uv run target-acumatica --help
tox -e lint    # ruff check + format
```

For implementation notes and conventions, see `AGENTS.md` (or `CLAUDE.md` if that was selected at generation).

## References

- [Hotglue Singer SDK](https://github.com/hotgluexyz/HotglueSingerSDK)

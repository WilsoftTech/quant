# ADR 0018: Signed read-only account history, a double-entry ledger, and encrypted personal fields

**Date:** 2026-12-25 · **Status:** Accepted

## Context
Phase 07 keeps the operator's real books. A real buy-and-sell cycle touches Binance (the USDT side) and a payment rail (MTN MoMo, Airtel Money or a bank, the UGX side). Neither side can be trusted from memory or from the market data: each must be read from its source of truth and reconciled.

Two Phase 01–02 guarantees stand in the way:
* AGENTS.md §3 forbids **every** signed Binance request.
* The safety tests assert that no code signs a request or sends an API-key header.

Binance documents only one way to read the operator's own P2P orders: the signed `USER_DATA` endpoint `GET /sapi/v1/c2c/orderMatch/listUserOrderHistory` (feasibility §3, [BINANCE_C2C_ORDER_HISTORY.md](../api/BINANCE_C2C_ORDER_HISTORY.md)). No mobile-money or bank API is documented for this use, so those sides arrive as statement files exported by the operator.

Statements carry personal data: counterparty names, phone numbers and free-text references. Uganda's Data Protection and Privacy Act, 2019 applies.

The operator approved the following on 2026-12-25:
* the amendment of AGENTS.md §3;
* the new dependencies `cryptography` (runtime) and `hypothesis` (development only);
* a generic, mapped CSV importer, because no statement samples exist yet;
* a conservative valuation policy, recorded in ADR 0019.

## Decision

### 1. Signed reads, in one module, for two paths
* AGENTS.md §3 now allows signed **GET** requests in `app/providers/binance_account/` only, and only to two documented paths:
  * `/sapi/v1/c2c/orderMatch/listUserOrderHistory` (Get C2C Trade History)
  * `/sapi/v1/account/apiRestrictions` (Get API Key Permission)

  Every other prohibition stands: no orders, no ad changes, no transfers, no withdrawals, no escrow release.
* **A separate contract.** `AccountHistoryProvider` (`app/providers/account_history.py`) has three methods: `key_permissions`, `order_history` and `aclose`. It is not the market-data contract. No market-data provider can sign, and the ledger cannot reach a market-data provider. Tests check both.
* **The client is closed by construction** (`BinanceSignedClient`):
  * Its only method is `get`, which refuses any path outside `SIGNED_PATHS`.
  * It appends `timestamp`, `recvWindow` (`BINANCE_RECV_WINDOW_MS`, 5,000 by default, at most 60,000) and the HMAC-SHA256 `signature` of the query string, sends `X-MBX-APIKEY`, and never follows redirects.
  * Signing is tested against Binance's published example vector.
* **The key is checked before every fetch.** `sync_orders` first reads `apiRestrictions` and refuses to continue (`UnsafeKeyError`) unless all three hold:
  * `enableReading` is true;
  * `ipRestrict` is literally `true`;
  * no other `enable*` or `permits*` flag is true. Only `enableReading` and `enableFixReadOnly` may be true.

  A flag Binance adds later is refused too, so the check fails closed.
* **The API process never loads the signed client.** Signed requests run only from the operator CLI (`scripts/ledger.py binance check-key | sync`). A test checks that nothing under `app/api` or `app/services/container.py` imports `providers.binance_account`.
* **Settings.** `BINANCE_ACCOUNT_HISTORY_ENABLED` is false by default. When it is true, startup requires `BINANCE_API_KEY` and `BINANCE_API_SECRET`, both `SecretStr`, never logged and never returned. The redaction filter also covers signatures, encryption keys and personal fields (tested).
* **Bounded use.** The provider uses `rows=100`, at most 100 pages per window, windows of at most 30 days, and the last 180 days only. It also spaces requests (1 s). Errors map to the existing classes (`PROVIDER_RATE_LIMITED`, `PROVIDER_UNAVAILABLE`, a rejected key); there is no retry loop.

### 2. A double-entry ledger, enforced twice
* **Domain** (`app/domain/ledger.py`, pure):
  * An `Account` has a type, a currency and a role. Roles: `GENERAL`, `EXCHANGE`, `EXCHANGE_FEE`, `CLEARING`, `CONVERSION`. A `JournalEntry` has signed postings (debit positive).
  * An entry balances per currency, every posting is non-zero, and an account holds one currency.
  * Corrections are reversing entries. A reversal cannot itself be reversed, and an entry can be reversed only once.
  * A currency exchange posts through one `CONVERSION` (trading) account per currency, so each currency balances on its own.
  * The fiat side of a P2P order goes to a `CLEARING` account until the matching statement line moves it.
* **Database** (migration `0007_ledger_accounting`):
  * A deferred constraint trigger rejects an entry with fewer than two postings, or one that does not balance per currency, at commit.
  * A composite foreign key `(account_id, currency)` keeps every posting in its account's currency.
  * `UNIQUE(reverses_id)` and a trigger refuse a second reversal and the reversal of a reversal.
  * The migration 0004 trigger `reject_history_change` makes the ledger, source, import and reconciliation tables append-only.
* **One rule per source.** A Binance order or a statement line becomes exactly one entry, under a stable key (`binance:order:{n}`, `statement:{source}:{hash}`). Re-fetching or re-importing therefore creates nothing new. An order whose stored content changes is reported as a conflict, never overwritten.
* **Conservative where Binance is silent.** Two semantics are undocumented:
  * the meaning of `tradeType` for **maker** orders;
  * whether `amount` is before or after `commission`.

  Maker orders are stored but not posted (`MAKER_SIDE_UNVERIFIED`), and they appear as reconciliation exceptions. Orders with a commission carry `COMMISSION_BASIS_UNVERIFIED`.

### 3. Reconciliation
* `reconcile` pairs orders with statement lines one to one, greedily and deterministically. A pair needs:
  * the exact amount;
  * the opposite direction (a BUY pays out, a SELL receives);
  * a rail the account accepts;
  * a time within the window (120 min by default, in `Africa/Kampala`; a date-only line matches its whole local day plus the window).

  The closest line wins, and ties go to the smallest key.
* Matches are stored. Everything unmatched is an exception, which the operator closes with a note (`explain`, optionally with a reclassifying entry). Exceptions are never deleted.

### 4. Statements and personal data
* **Statement formats are UNKNOWN.** The importer is generic: each source in a reviewed TOML file (`LEDGER_CONFIG_FILE`, example `ledger/ledger.example.toml`) maps CSV columns to fields.
  * Parsing is strict, with size caps, and its errors never quote a cell value.
  * The importer stores the file's SHA-256. Re-importing the same file stores nothing.
* **Column encryption.** Memo and counterparty are the only personal fields kept, and they are encrypted with Fernet (AES-128-CBC with HMAC-SHA256, from `cryptography`).
  * They go to a separate table (`source_record_personal`), the only ledger table whose rows may be deleted.
  * `LEDGER_ENCRYPTION_KEYS` holds up to five keys. The first encrypts and all of them decrypt (MultiFernet), so a key can be rotated.
  * Without keys, a statement with personal fields is refused. The API process has no keys and returns only `has_personal_data`.
  * `purge-personal` deletes the fields after `LEDGER_PERSONAL_DATA_RETENTION_DAYS` (365 by default, 30 to 3,650). The amounts and the books stay.
  * Binance's `counterPartNickName` is never parsed.
* **Control surface.** As in ADR 0017, every write goes through the operator CLI (`scripts/ledger.py`). The API stays GET-only and labels every ledger view `books: REAL`. The ledger is separate from the `PAPER` tables.

## Consequences
* The codebase can now sign requests. The blast radius is one module, two GET paths and a key that must be read-only and IP-restricted, and every boundary is tested. A leaked key still exposes the operator's order history, so the IP restriction is required, not advised.
* The ledger runs without a key or statements, but it reconciles nothing real until both exist. The acceptance criterion of a month of real reconciliation stays blocked until then.
* Maker orders and commission amounts need manual attention until Binance documents them, or until real orders show their meaning. A closed explanation records each decision.
* Losing every key in `LEDGER_ENCRYPTION_KEYS` makes the personal fields unreadable. The books stay intact. Back the keys up separately from the database.
* Anyone with database write access as the owner can drop the triggers. Protect `DIRECT_DATABASE_URL` accordingly, as with tariffs (ADR 0012).

## Revisit when
* Binance documents the maker side or the commission basis, or real orders settle them.
* The operator provides real statement exports. Each mapping is then reviewed against a sanitized sample.
* A documented mobile-money or bank API appears, or a second user needs the ledger (Phase 10: authentication, per-tenant keys).

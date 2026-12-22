# Project Architecture

## Runtime shape

Silver Estimate is a PySide6 desktop application with a local SQLCipher
database. Windows 10/11 is the supported packaged platform; macOS and Linux are
lint/type development environments.

```text
Qt views and dialogs, and the controllers that open them
  -> domain and application services, which never open a window
  -> role-specific repositories
       -> query repositories
       -> command repositories
       -> synchronization repositories
  -> SqlCipherConnectionBroker
       -> owner-thread write connection
       -> keyed, cancellable worker read connections
  -> encrypted database, WAL, and journals
```

## Database startup

After authentication and device-secret retrieval, `StartupController` shows an
indeterminate `MaintenanceProgressDialog`. Its worker runs the normal database
constructor, including journal recovery, key derivation, schema upgrades and all
integrity checks, then checkpoints and closes its writer. No open connection or
cursor crosses back to Qt's GUI thread. A one-use detached manager handoff checks
file freshness and opens a new authenticated writer on the GUI thread. Pending
first-run credentials are promoted only after successful initialization. Failed
opens roll back uncommitted work and close the connection on its owner thread.

The modal dialog cannot be dismissed while an upgrade/recovery operation is
running. Authentication and device-secret access still run on the GUI thread,
as does the final writer open. Startup remains synchronous to its caller through
Qt's nested event loop; full scans are not repeated during attachment. Other
`DatabaseManager` constructor callers keep their existing synchronous contract.

## Live database maintenance

Password changes and catalog imports use `run_database_maintenance` with an
exclusive `DatabaseMaintenanceJob`. The GUI reserves the original broker without
waiting. The worker drains existing readers and opens a separate writer before a
queued Qt slot closes the GUI writer. Keeping the worker writer open prevents
that close from performing a last-connection WAL checkpoint on the GUI thread.
The original manager exposes no writer during the operation; its broker blocks
new readers, and the existing draft-recovery maintenance guard pauses writes.

The worker manager has separate connection, cursor, guard and repositories.
Password verification, Argon2 hashing, credential staging/promotion, rekey
export, validation and file switching all run on the worker. Catalog file
parsing, validation and merge/replace also run there. The existing transaction,
snapshot-removal protections and replacement confirmation remain.
No database provider or widget is read by the worker; the UI captures those
inputs first.

After the worker closes/checkpoints its session and terminates, the GUI restores
its writer and releases the original broker. Rekey updates that broker's key so
previously captured factories also work. Failed jobs roll back unfinished
transactions. A failed GUI reopen leaves readers blocked and reports that a
restart is needed; the operation may already have committed. Password recovery
hashes are cleared only on success or confirmed rollback, and retained when the
outcome is uncertain. Duplicate page/command submissions are rejected.

## UI and controller boundaries

- `domain/`, `persistence/`, `security/` and `services/` never import `ui/`, `controllers/` or `PySide6.QtWidgets`; `tests/unit/test_architecture_boundaries.py` checks it. A service raises or returns what happened, and the controller or screen that called it tells the user.
- `controllers/` holds what opens windows for the whole app: sign-in (`authentication.py`), start-up, navigation, live rates, deleting vouchers by range, and `MainCommands`, which menus and the Settings buttons call directly. A command shows its own messages and returns nothing.
- `ApplicationBuilder` opens the database and creates `MainWindow`, which builds its own commands, controllers and entry screen after it is first shown.
- `EstimateEntryWidget` is a `QWidget` that explicitly owns workflow, layout, table, and totals controllers. The workflow controller loads, saves, renumbers and deletes estimates; the table controller looks items up. Both ask the database directly. Entry layout/table/totals/workflow controllers and recovery use a checked `EstimateEntryWidget` host; layout-created controls have concrete Qt types, and the former catch-all `__getattr__` is removed. Cross-controller calls name the target controller. Optional-member checks (`union-attr`) are enabled for this area.
- `SilverBarDialog` provides a keyboard list workspace with immediate atomic membership changes and focused load, optimization, print, and UI controllers. Ctrl+P submits a full immutable list snapshot for printing, atomically issues that same snapshot, and resets to fresh weight entry. `SilverBarHistoryDialog` unifies active/issued lists and individual bars, using separate latest-request runners for list search, bar search, and full list details. Issued contents, reprinting, and reopening share one detail page. The old assignment/transfer UI and controller facade are removed.
- `LatestRequestRunner[RequestT, ResultT]` owns one persistent worker, a monotonically increasing generation, cooperative cancellation, and at most one pending replacement request. Only the latest generation may deliver a result.
- SQLite background work uses a connection owned by its worker thread and a progress handler bound to the cancellation event.
- Printing is described under [Printing](#printing).
- `SettingsDialog` is a navigation, dirty-state, validation, apply/defaults, and accept/reject coordinator over independent appearance, live-rate, printing, data-management, logging/diagnostics, and security pages. Pages do not depend on `MainWindow`: typed controllers use narrow callbacks and database protocols, `PasswordChangeService` owns credential staging and SQLCipher rekey orchestration, and database backup and restore return explicit success or failure outcomes.
- `ApplicationSettings` is the sole production `QSettings` interpreter. `SettingsKey` centralizes the schema, typed readers normalize values and enforce ranges, and ordered forward migrations advance `meta/settings_schema_version`. Production controllers never receive raw keys or Qt-shaped return values.
- Shared display helpers keep user-facing dates in `DD/MM/YYYY` form and currency in Indian-grouped rupees across models and history dialogs.
- History and management tables use shared dense-table styling and explicit empty states; settings surfaces saved/unsaved feedback without controller compatibility aliases.

Views cancel work, disconnect delivery, and let workers exit normally during shutdown. `QThread.terminate()` is prohibited.

## Estimate application data

`domain/estimate_entry.py` owns the frozen row, calculation-state, save/load and
save-outcome data classes.

Before save or current-entry preview, the workflow passes the rows on screen to
`EstimateEntrySnapshot.capture()`. It numbers the rows, assigns stable line keys,
and captures a tuple of frozen rows and numeric inputs. Subsequent
screen edits cannot change that request. `EstimateEntryPersistenceService` consumes
only this snapshot and the database; it imports no UI. It validates rows and
totals before saving once through `store_estimate`, which also words the outcome.
The database owns the atomic transaction. `load_saved_estimate` reads an estimate
back; a line it cannot read stops the opening, because the next save would drop it.

This is an incremental contract improvement. Native entry controllers remain
coupled to their Qt widget, while the application save input is independent of Qt.
Silver-bar controllers likewise use checked native-widget dependencies and explicit
state ownership. Database lifecycle orchestration remains open.

## Printing

Estimates and silver-bar lists go through the same five modules in `ui/`:

- `print_report.py` turns an estimate or a bar list into a `Report`: finished
  text in sections, columns and final figures. It works out subtotals, the
  decimals of each column and the grand total, and knows nothing of paper.
- `print_painter.py` splits a report into pages and draws them. The preview, PDF
  files, paper and the sample in Settings all use it, so they cannot differ.
  Headings repeat on every page, a row is never split, and a total stays with its
  last row. A report that does not fit raises `PrintLayoutError` before the print
  starts, so no blank page comes out.
- `print_manager.py` holds the printer, print font and Tunch choice for one print.
  It prepares a `PrintPayload`, shows the preview, prints, and writes PDF files
  through a temporary file. `PrintOutputOutcome` says what became of it.
- `print_preview.py` is the preview window: Qt's preview canvas under the
  application's own toolbar.
- `print_page_settings.py` reads and saves the printer, paper, margins and zoom,
  and stops a quick print whose saved printer is missing.

Preparing a report takes a few milliseconds, so it runs directly and not on a
worker. The entry screen captures its rows at once and opens the preview from a
timer, after the form has been cleared for the next estimate.

Only a successful print counts as printed. Saving a PDF or closing the preview
does not issue a silver-bar list.

## Persistence

Fresh schema-v10 creation, mandatory indexes, validation,
and the schema-version write run in a single transaction. Any other schema
version, and unversioned schemas, fail closed. The silver-bar availability index is:

```sql
(status, list_id, weight, date_added DESC, bar_id DESC)
```

Mandatory indexes are created under savepoints so every failure can be reported before the transaction rolls back. Final validation checks tables, columns, indexes, foreign keys, and schema version.

Each list screen reads every matching row with one query, in the order its index
provides. There are no pages, limits or separate counts: 30,000 estimates take under
a second in the background, so partial loading was not worth its code. The item
picker alone stops at 500 matches.

History reads stored header totals and works out each grand total in the background.
Estimate line items are loaded only when a record is opened or printed. Catalog
imports use bulk upserts in one transaction.

Silver-bar persistence is owned directly by `SilverBarQueryRepository`, `SilverBarCommandRepository`, and `SilverBarSynchronizationRepository`. `DatabaseManager` lazily exposes each role.

Storage reports failure in one way (`persistence/errors.py`). A lookup returns
the record, or `None` only when there is no such record. A write returns its
useful result, or nothing. Everything else raises `StorageError`, which means
nothing was changed; its `RefusedError` form means a rule said no, such as
changing a bar that is in an issued list. Screens catch `StorageError` where
they can tell the user what did not happen.

Database consumers are typed with `DatabaseManager` itself; the per-consumer
protocols were removed because each had this one implementation. Repositories
use their transaction connection directly and do not depend on private
prepared cursors owned by `DatabaseManager`.

## Encrypted database lifecycle

The active format is machine-bound SQLCipher. `DatabaseManager` reads SQLCipher's
16-byte in-file salt, derives an Argon2id password key, combines it with a random
256-bit device secret from local-machine Windows Credential Manager, and passes the final raw 32-byte key to
`SqlCipherConnectionBroker`. Every connection is keyed before reading
`sqlite_master`, verifies that it encrypts in that format, authenticates the
database, and then applies foreign keys, WAL, `synchronous=FULL`, memory-only
temporary storage, the application cache size, and `mmap_size=0`.

Worker APIs carry a connection factory, never a database path or raw key.
Maintenance mode blocks new readers and cancels/drains current readers before
backup, restore, rekey, or wipe. `QLockFile` ownership is acquired
before authentication or storage mutation.

Password verification is separate from Qt widgets and database-key derivation.
`PasswordHashService` owns and strictly enforces the direct `argon2-cffi`
Argon2id policy.
`AuthService` owns login-time verification and the distinction between
credential mismatch and malformed credential data. `CredentialStore` remains
the only Windows Credential Manager boundary.

The `SILVDB01` importer, its AES-GCM dependency, the two-file SQLCipher
migration and the v8/v9 schema upgrades have been retired. Existing files
without the local device secret, plaintext files, unversioned files, and any
schema other than v10 fail closed.

Encrypted `.sedbbackup` archives contain a machine-bound SQLCipher database and a
digested non-secret manifest. Restore prepares and validates a copy, then replaces
the live file with one rename and closes the app; it needs no journal. Password
change uses a journalled copy-and-switch and removes its rollback file after
successful validation.

## DDA live-rate path

`DdaCurrentRatesClient` hydrates anonymously from `https://ddajewels.com/api/v1/rates/current`. `DdaRateStream` then consumes `https://ddajewels.com/sse/rates`. Both use Qt's network stack on the GUI thread, driven by reply and timer signals, so stopping aborts requests at once and no worker thread is involved. `LiveRateController` owns the stream; the estimate screen's refresh button asks the controller and has no fetch of its own.

Only item ID `cmomws5tw000004i5k5t6yrnw` is accepted. The customer-facing `finalRate` and `PER_KG` unit are mandatory; `baseRate` and item names are ignored. The stream validates schema version 1, timestamps, sequence order, values, and event shapes.

SSE is primary. A disconnected stream polls current-rates every 10 seconds, sequence gaps trigger one reconciliation, and no activity for 45 seconds marks the socket stale. Reconnect delays are jittered around 1, 2, 4, 8, and 10 seconds. A verified cached snapshot supplies the offline/stale state.

## Quality boundaries

- Ruff enables Bugbear, Simplify, Performance and the Bandit security rules. The complexity rules are off: every large function was exempted, so they checked nothing.
- Mypy fully checks all modules and applies strict-definition/generic/call rules to async runners, encryption, DDA transports, new repository roles, facades, settings pages, and print reports.
- Windows CI runs Ruff, mypy, the test suite and the full-startup smoke tests on
  every push and pull request.
- `UnhandledErrorReporter` is installed while the application runs. Qt hands an
  exception that escapes a slot to `sys.excepthook`; the reporter logs it and shows
  one plain message, at most once a minute for the same place.

## Extension rules

- Add a typed domain type before adding another dictionary-shaped cross-layer contract.
- Add repository reads, writes, and reconciliation to the corresponding role rather than the public facade.
- Load whole lists in the background, and measure before adding a limit.
- Use `LatestRequestRunner` for replaceable UI work. Every runner must have one owner that calls cooperative `shutdown()`; never submit new work after shutdown.
- Keep preview, PDF export and paper on the one painter in `print_painter.py`. A new figure or column belongs in `print_report.py`; how it looks belongs in the painter.
- Keep the preview toolbar in the application's own `PrintPreviewDialog`; do not depend on the widgets inside Qt's stock preview dialog.
- Keep DDA selection pinned to the stable item ID and `finalRate`.

# Data Model & Relationships - Silver Estimation App

## Database Schema Relationships

### Entity Relationship Diagram (Conceptual)

```
estimates (1) ----< (M) estimate_items
estimates (1) ----< (M) silver_bars
items (1) ----< (M) estimate_items
silver_bars (M) >---- (1) silver_bar_lists
silver_bars (1) ----< (M) bar_transfers
```

## Core Tables

### 1. items
**Purpose**: Master catalog of silver items

| Column     | Type    | Constraints                         | Description                         |
|------------|---------|-------------------------------------|-------------------------------------|
| code       | TEXT    | PRIMARY KEY                         | Unique item identifier              |
| name       | TEXT    | NOT NULL                            | Item description                    |
| tunch      | TEXT    | NULL                                | Optional free-text Tunch value for print |
| purity     | REAL    | DEFAULT 0                           | Numeric Purity/Tunch multiplier %; values above 100 are valid |
| wage_type  | TEXT    | DEFAULT 'P'                         | 'PC' or 'WT'                        |
| wage_rate  | REAL    | DEFAULT 0                           | Rate per piece/weight               |

### 2. estimates
**Purpose**: Estimate header records

| Column              | Type    | Constraints        | Description                |
|--------------------|---------|-------------------|----------------------------|
| voucher_no         | TEXT    | PRIMARY KEY       | Unique estimate ID         |
| voucher_no_int     | INTEGER |                   | Numeric voucher key for ordering/pagination |
| date               | TEXT    | NOT NULL          | Estimate date              |
| silver_rate        | REAL    | DEFAULT 0         | Current silver rate        |
| total_gross        | REAL    | DEFAULT 0         | Gross weight total         |
| total_net          | REAL    | DEFAULT 0         | Net weight total           |
| total_fine         | REAL    | DEFAULT 0         | Fine silver total          |
| total_wage         | REAL    | DEFAULT 0         | Total wage amount          |
| note               | TEXT    |                   | Optional note              |
| last_balance_silver| REAL    | DEFAULT 0         | Previous balance (silver)  |
| last_balance_amount| REAL    | DEFAULT 0         | Previous balance (amount)  |

### 3. estimate_items
**Purpose**: Line items for estimates

| Column      | Type    | Constraints                           | Description         |
|-------------|---------|---------------------------------------|---------------------|
| id          | INTEGER | PRIMARY KEY AUTOINCREMENT             | Unique ID           |
| voucher_no  | TEXT    | FOREIGN KEY → estimates ON DELETE CASCADE | Parent estimate   |
| item_code   | TEXT    | FOREIGN KEY → items ON DELETE SET NULL    | Item reference    |
| item_code_snapshot | TEXT | | Saved code independent of the catalog reference |
| tunch | TEXT | NULL | Saved print Tunch; NULL remains an intentional empty value |
| snapshot_version | INTEGER | NOT NULL DEFAULT 1 | Catalog-independent snapshot policy version |
| item_name   | TEXT    |                                       | Saved item description |
| gross       | REAL    | DEFAULT 0                             | Gross weight        |
| poly        | REAL    | DEFAULT 0                             | Poly/stone weight   |
| net_wt      | REAL    | DEFAULT 0                             | Net weight          |
| purity      | REAL    | DEFAULT 0                             | Numeric Purity/Tunch %; no 100% cap |
| wage_rate   | REAL    | DEFAULT 0                             | Applied rate        |
| pieces      | INTEGER | DEFAULT 1                             | Quantity            |
| wage_type   | TEXT    |                                       | Applied `PC`/`WT` wage mode |
| wage        | REAL    | DEFAULT 0                             | Wage amount         |
| fine        | REAL    | DEFAULT 0                             | Fine silver weight  |
| is_return   | INTEGER | DEFAULT 0                             | Return flag         |
| is_silver_bar| INTEGER| DEFAULT 0                             | Silver bar flag     |
| line_key    | TEXT    |                                       | Stable line identity used for bar synchronization |

### 4. silver_bars
**Purpose**: Silver bar inventory tracking

| Column             | Type    | Constraints                              | Description          |
|-------------------|---------|------------------------------------------|----------------------|
| bar_id            | INTEGER | PRIMARY KEY AUTOINCREMENT                | Unique bar ID        |
| estimate_voucher_no| TEXT   | FOREIGN KEY → estimates ON DELETE CASCADE | Source estimate      |
| weight            | REAL    | DEFAULT 0                                | Bar weight           |
| purity            | REAL    | DEFAULT 0                                | Numeric Purity/Tunch %; no 100% cap |
| fine_weight       | REAL    | DEFAULT 0                                | Fine silver content  |
| date_added        | TEXT    |                                          | Creation timestamp   |
| status            | TEXT    | DEFAULT 'In Stock'                       | Current status       |
| list_id           | INTEGER | FOREIGN KEY → silver_bar_lists ON DELETE SET NULL | Assigned list |
| source_line_key   | TEXT    |                                          | Stable source estimate-line identity |

### 5. silver_bar_lists
**Purpose**: Grouping mechanism for silver bars

| Column         | Type    | Constraints                | Description                 |
|----------------|---------|---------------------------|-----------------------------|
| list_id        | INTEGER | PRIMARY KEY AUTOINCREMENT  | Unique list ID              |
| list_identifier| TEXT    | UNIQUE NOT NULL           | Human-readable ID           |
| creation_date  | TEXT    | NOT NULL                  | Creation timestamp          |
| list_note      | TEXT    |                           | Optional description        |
| issued_date    | TEXT    |                           | Timestamp when list issued  |

### 6. bar_transfers
**Purpose**: Silver bar movement history

| Column        | Type    | Constraints                               | Description         |
|---------------|---------|-------------------------------------------|---------------------|
| id            | INTEGER | PRIMARY KEY AUTOINCREMENT                 | Unique transfer ID  |
| transfer_no   | TEXT    |                                           | Transfer reference  |
| date          | TEXT    |                                           | Transfer timestamp  |
| silver_bar_id | INTEGER | FOREIGN KEY → silver_bars ON DELETE CASCADE | Bar reference      |
| list_id       | INTEGER | FOREIGN KEY → silver_bar_lists ON DELETE SET NULL | List reference |
| from_status   | TEXT    |                                           | Previous status     |
| to_status     | TEXT    |                                           | New status          |
| notes         | TEXT    |                                           | Transfer notes      |

### 7. schema_version
**Purpose**: Current schema-format gate

| Column       | Type    | Constraints        | Description           |
|--------------|---------|-------------------|-----------------------|
| id           | INTEGER | PRIMARY KEY       | Version ID            |
| version      | INTEGER | NOT NULL          | Schema version number |
| applied_date | TEXT    | NOT NULL          | Schema creation timestamp |

## Data Relationships & Cascading Rules

### 1. Estimates → Estimate Items
- **Relationship**: One-to-Many
- **Cascade**: DELETE CASCADE
- **Behavior**: Deleting an estimate removes all its items

### 2. Items → Estimate Items
- **Relationship**: One-to-Many
- **Cascade**: ON DELETE SET NULL
- **Behavior**: Deleting an item leaves its optional catalog reference NULL; saved code, name, Tunch and numeric line snapshots remain intact

### 3. Estimates → Silver Bars
- **Relationship**: One-to-Many
- **Cascade**: DELETE CASCADE
- **Behavior**: Deleting an estimate removes its silver bars

### 4. Silver Bar Lists → Silver Bars
- **Relationship**: One-to-Many
- **Cascade**: ON DELETE SET NULL
- **Behavior**: Deleting a list unassigns bars but keeps them

### 5. Silver Bars → Bar Transfers
- **Relationship**: One-to-Many
- **Cascade**: DELETE CASCADE
- **Behavior**: Deleting a bar removes its transfer history

## Data Integrity Rules

1. **Item Codes**: Must be unique, uppercase
2. **Voucher Numbers**: Sequential, numeric
3. **Silver Bars**: Created only on first estimate save
4. **Calculations**: Net = Gross - Poly, Fine = Net × (Purity/100). Numeric Purity/Tunch is finite and non-negative, and may exceed 100; 10.00 g at 125.50% yields 12.55 g fine. Do not add a 100% database constraint or clamp fine weight to net weight.
5. **Wage Types**: PC (per piece) or WT (per weight)
6. **Status Values**: `In Stock`, `Assigned` and `Issued`
7. **Stable Line Identity**: `estimate_items.line_key` links a source line to `silver_bars.source_line_key`
8. **Tunch**: Optional free-text catalog value with no percentage cap; estimates print the line snapshot captured at save. This text field is distinct from numeric `purity`, which drives calculations.

## Historical Schema Versions

The runtime creates and opens version 10 only. The transitions below are history.

### Version 0 → 1
- Established the silver-bar/list/transfer schema and normalized missing baseline columns.

### Version 1 → 2
- Added `issued_date` to `silver_bar_lists` for issuance/reactivation history.

### Version 2 → 3
- Added `estimates.voucher_no_int` and backfilled numeric voucher values for stable keyset ordering.

### Version 3 → 4
- Added `estimate_items.wage_type` so persisted lines retain their applied wage mode.

### Version 4 → 5
- Added `estimate_items.line_key` and `silver_bars.source_line_key` for stable, idempotent bar synchronization.

### Version 5 → 6
- Recomputed stored regular-item `total_gross` and `total_net` estimate summaries.
- Added/validated the silver-bar availability index used by filtered keyset pages.

### Version 6 → 7
- Added nullable `items.tunch`.
- Tunch remains an item-master value and is not copied into `estimate_items`.

### Version 7 → 8
- Changed `items.tunch` from a constrained numeric value to free text.

### Version 8 → 9
- Adds independent item-code and Tunch snapshots and snapshot policy version 1.
- Freezes metadata still available at upgrade without recalculating numeric fields.
- Fills missing wage modes once and assigns missing line keys. Lost codes remain
  unknown; their lines stay visible, printable and saveable.
- Catalog removal clears only the optional master reference, preserving snapshots.

### Additions within version 10

- `kept_drafts` holds recovery copies the user chose to decide about later (`token`
  primary key, `voucher_no`, `payload`, `updated_utc`). A database or backup without
  it gains it when it is next opened.
- `bar_list_numbers` remembers the last silver-bar list number given out each day
  (`day` primary key, `last_number`), so a deleted list's number is not used again.
- Seven indexes that repeated a primary key, a unique column or the start of a
  longer index are dropped when the database is next opened.

Fresh schema creation, mandatory indexes, validation, and the schema-version
write run in one transaction. Any failure rolls the full setup back.

The 8 → 9 and 9 → 10 upgrade steps shipped up to v4.07, so an older database must be
opened once with v4.04 to v4.07 first.

## Performance-Critical Indexes

- Estimate history: `(voucher_no_int DESC, voucher_no DESC)`
- Estimate lines: `(voucher_no, line_key)`
- Available bars: `(status, list_id, weight, date_added DESC, bar_id DESC)`
- Bar synchronization: `(estimate_voucher_no, source_line_key)`

### Version 9 → 10: encrypted draft recovery

Adds `estimate_draft` without rewriting saved business records. Its singleton row
has `slot` (primary key, constrained to 1), ownership `token`, `voucher_no`, JSON
`payload` and `updated_utc`, all required. It has no foreign key to estimates: a
new draft may have no saved voucher. The payload is encrypted by SQLCipher along
with the rest of the database and contains no separate plaintext sidecar.
Schema creation, version staging and validation share one transaction.

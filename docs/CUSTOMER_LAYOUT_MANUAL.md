# Customer layout profiles — training manual

Every customer prints a purchase order in its own layout. The same physical
column can mean different things depending on the customer — especially
**case qty**, **piece qty** and **price**. This feature lets you teach the
app, per customer, what each of its column labels means.

## How it works

1. When a PDF is transcribed, the app reads the **customer name from the
   document header** (the store issuing the PO — Arabic POs give the
   Arabic name, English POs the English name).
2. It looks for that customer in `customer_column_map.csv` (repo root, next
   to `mappings.csv` and `column_map.csv`).
3. If a profile matches, that customer's header labels are interpreted with
   the mapping you recorded. If not, the default interpretation is used and
   the transcription is **flagged as unidentified**.

## What you maintain: `customer_column_map.csv`

One row per customer label that needs a specific interpretation:

```
customer,header,output_name
```

| Column | Meaning | Tips |
|---|---|---|
| `customer` | The store issuing the PO, as printed in the header | Partial names are fine: `nesto` matches "Nesto Hypermarket Kuwait". Arabic works: `نستو`. |
| `header` | The label exactly as it appears in that customer's table header | e.g. `Ord.Qty`, `Unit.Cost`, `الكمية الكرتون`. Copy it straight from `transcript.md`. |
| `output_name` | A canonical column name (list below) | Must be spelled exactly as listed. |

### Allowed `output_name` values

| Value | Column it feeds |
|---|---|
| `serial_no` | the document's own line/S.No |
| `barcode` | barcode |
| `item_code` | item code / article / SKU |
| `description` | item description |
| `case_quantity` | case qty (cartons) |
| `piece_quantity` | piece qty (units) |
| `carton_quantity` | carton qty where distinct from case |
| `price` / `unit_price` / `selling_price` | price columns |
| `total_amount` / `total_cost` / `purchase_total` | line totals |
| `quantity` / `required_quantity` | generic quantity — needs a UOM column (below) |
| `uom` | the row's unit-of-measure column |

### When a quantity depends on two columns (qty + UOM)

Some customers print a single quantity column whose meaning changes row by
row — the row's **UOM** cell decides whether the figure is cases or pieces.
Handle this with the optional **4th column** of the mapping file:

```
customer,header,output_name,uom_header
nesto,ord. qty,quantity,uom
gulfmart,qty,quantity,pack type
```

- `header` — the customer's quantity label (e.g. `Ord.Qty`).
- `output_name` — must be `quantity` or `required_quantity` (the generic
  quantity slot).
- `uom_header` — the customer's UOM label (e.g. `UOM`, `Pack Type`,
  `الوحدات`). Its cell is read on every row.

The converter then interprets each row's UOM cell:

| UOM cell contains | Quantity goes to |
|---|---|
| CAR=..., PCK, Case, Carton, كرتون | `case_quantity` |
| EA, Each, PCS, Piece, حبة | `piece_quantity` |
| anything else | the store's UOM rule (`mappings.csv`), else `case_quantity` |

This also handles a combined cell like `24.000 PCS` (quantity and UOM in
one cell) and UOM labels written in Arabic.

### Matching rules

- **Customer name**: matching ignores case, punctuation and Arabic letter
  variants (ة/ه, ي/ى, أ/ا, diacritics). A partial match is accepted in
  either direction, and the **longest** matching profile wins when names
  overlap.
- **Header labels**: matched the same way as `column_map.csv` — case,
  punctuation (dots, dashes, slashes) and Arabic variants are ignored.
- **Precedence**: `customer_column_map.csv` → `column_map.csv` → built-in
  defaults. A customer row only overrides the global mapping *for that
  customer*.
- Edits take effect on the next transcription — **no server restart
  needed**.

## Customer codes: `mappings.csv`

The header CSV's `internal_customer_code` / `branch_code` columns are filled
by mapping the customer name extracted from the PDF (see the previous
section — the issuer named in the letterhead, Arabic POs give the Arabic
name) to the code **you** define in `mappings.csv` (repo root):

```
customer_name,branch,customer_code,branch_code
جمعية أبو حليفة التعاونية,,CUST-014,
جمعية أبو حليفة التعاونية,فرع قطعة 9,CUST-014,BR-09
City Hypermarket Commercial Co KSCC,JAHRA,CUST-021,BR-JA
```

- `customer_name` / `branch` — as printed on the PO; partial names match
  (`city hyper` matches "City Hypermarket Commercial Co KSCC"), Arabic
  letter variants are normalized, and a row **without** a branch applies to
  every branch of that customer.
- `customer_code` / `branch_code` — your internal codes, written verbatim
  into the header CSV. Leave `branch_code` empty for customer-level rows.
- Matching tries the name **exactly as extracted from the PDF first** (the
  Arabic spelling for Arabic POs), then the English translation if the
  translation pass ran — so you can key rows on either spelling.
- No matching row → the code columns stay empty; add a row and re-run.

## Onboarding a new customer (5 steps)

1. Transcribe one of their PDFs. If the customer is not known yet, the
   history shows `"customer_identified": false` and the server logs a
   warning naming the customer string it saw.
2. Open `transcription_store/<transcription-id>/transcript.md` and copy the
   exact header labels of the item table.
3. Decide what each label means for this customer (check a few rows against
   the PDF — quantities and prices must make sense).
4. Add rows to `customer_column_map.csv`, one per label that differs from
   the default. You do not need rows for labels that already map correctly.
5. Re-transcribe the PDF and verify the CSV. The history entry should now
   show `"customer_identified": true` and `"customer_profile": "<name>"`.

## Checking identification from the backend

Every transcription appends an entry to `transcription_history.json` with:

```json
{
  "customer_name": "Nesto Hypermarket Kuwait",
  "customer_identified": true,
  "customer_profile": "nesto"
}
```

- `customer_identified: false` → the customer wasn't found; add a profile
  row for the name shown in `customer_name`.
- The same three fields are also written to the store's `metadata.json`.

## Worked example

Nesto's `Ord.Qty` means **pieces**, but Gulf Mart's `QTY` means **cases**:

```
nesto,ord. qty,piece_quantity
gulf mart,qty,case_quantity
```

The same label `QTY` in a document from a *different* customer keeps the
default interpretation — mappings never leak across customers.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `customer_identified` is false | The header name differs from your `customer` spelling. Copy the exact string from the history entry's `customer_name`. |
| Rows use the default interpretation despite a profile | Check the `header` spelling against `transcript.md`; punctuation/case differences are fine, wording differences are not. |
| A label maps correctly for customer A but wrong for B | Add a row under B's customer; A is unaffected. |
| Edit to the CSV doesn't seem to apply | It applies to the **next** transcription; re-transcribe the PDF. |

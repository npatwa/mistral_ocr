# Shared issuer-layout registry — promotion guide

Stage 3 of the multi-tenant knowledge flow. A tenant's layout lessons are
copied into a **shared registry** that every deployment of the app can use —
with a machine-enforced guarantee that **no order data travels with them**.

## The line we enforce

| Shared (the registry) | Never shared (stays in the tenant) |
|---|---|
| `"U-Gross Cost" -> price` | Order PDFs, transcripts, item/price CSVs |
| `"Qty by Unit" -> quantity (UOM: UOM)` | Buyer internal codes (`mappings.csv`) |
| "later pages often drop the Total Amount header" | Regression baselines, ratings, history |

The layout of a store's PO is created by the **store**, not by the supplier
that received it — so sharing "how Circle Co formats paper" leaks nothing
about any supplier's items, volumes, or negotiated prices. The scrub gate
below makes that a failing test, not a promise.

## Profile shape (schema version 1)

```json
{
  "issuer": "Circle United General Trading Co",
  "column_map":  [{"header": "U-Gross Cost", "output_name": "price"}],
  "uom_rules":   [{"header": "Qty by Unit", "output_name": "quantity",
                   "uom_header": "UOM"}],
  "quirks":      ["later pages often drop the Total Amount header"],
  "meta":        {"tenant": "acme", "validated_orders": 3, "note": "..."}
}
```

- `issuer` — the store as printed on the PO letterhead (Arabic works;
  matching folds letter variants, case and punctuation, same as
  `customer_column_map.csv`).
- `column_map` / `uom_rules` — only the documented canonical `output_name`
  values are accepted; generic quantities (`quantity`, `required_quantity`)
  require a `uom_header`.
- `quirks` — short generic structural notes (max 200 chars each).

## The scrub gate (why a dirty profile cannot be promoted)

`validate_profile` rejects — and logs the exact reason — when a profile:

1. contains **any digit run of 4+** (barcodes, order numbers like `235908`,
   item codes) anywhere: headers, quirks, meta notes;
2. contains **any decimal number with 2+ places** (prices like `27.45`);
3. contains **letter/digit code tokens** (`CUST-001`, `BR-09`, `UNLV027`,
   `13C173`);
4. has **unknown fields** at any level — there is structurally no place for
   a table row to hide;
5. has an `output_name` outside the canonical list, a generic quantity
   without a `uom_header`, a non-derived `issuer_key`, or oversized
   collections (a 150-row "profile" is a data dump).

Rejections are returned as plain-language reasons, safe to show to the
customer whose profile was rejected.

## Usage

```bash
# Promote (validates + scrubs + merges + appends the audit log):
python -m app.layout_registry promote profile.json --actor ops --note "validated on 3 live orders"

# Inspect:
python -m app.layout_registry show "Circle United General Trading Co"
python -m app.layout_registry export --tenant acme
```

A successful promotion prints the **diff** — the tenant's entire footprint
on the shared knowledge:

```
Accepted for Circle United General Trading Co:
new issuer: Circle United General Trading Co
  + "U-Gross Cost" -> price
  + "U-Net Cost" -> price
  + "Qty by Unit" -> quantity (UOM: UOM)
  + note: later pages often drop the Total Amount header
```

## Files

- `layout_registry.json` — the shared registry (issuer key → profile);
  runtime data, not committed (see `.gitignore`).
- `layout_registry_log.jsonl` — append-only audit trail: one entry per
  accepted promotion with its diff, actor and tenant. `export` reads this;
  this is the "what did we ever share?" answer for customers.
- Programmatic use: `from app.layout_registry import promote_profile,
  validate_profile, load_registry, export_contributions`.

## What this does NOT do yet (deliberate scope)

- **No sync**: tenants do not pull the registry automatically yet; the
  promoted entries are currently consumed by re-adding them to a
  deployment's `customer_column_map.csv`. Registry→profile application is
  the next phase.
- **No per-tenant hosting**: this module is deployment-local. Wire it into
  the tenant's own server; the registry file travels only through your
  controlled promotion channel.

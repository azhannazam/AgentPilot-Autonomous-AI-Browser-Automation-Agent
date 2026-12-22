# Example instructions for the bundled demo site

These are offered as one-tap templates in the UI (FR-TS-3). Use start URL `http://localhost:8080`
and credential set `demo`.

1. **Reference scenario** — Open the demo website, log in using the provided test account, find all
   pending orders, export them to CSV and generate a summary.
2. Log in and report how many orders are shipped.
3. Export all cancelled orders to CSV.
4. Extract the customers table to CSV (all pages).
5. Search customers for "Okafor" and report their email.
6. Open order ORD-1002 and report its status and total.
7. Mark order ORD-1004 as shipped. *(requires human approval)*

`demo_site_seed.json` holds the deterministic seed data and the ground truth used by tests and the
evaluation harness; `expected_pending_orders.csv` is the exact CSV content the reference scenario
must produce. Example outputs from a real run are added in Phase 2.

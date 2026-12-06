# Shared fundamentals contract (producer)

## Purpose and compatibility boundary

This document defines an additive data contract between `Options-Selling` and `Swing-Trading-`. It does not change either repository's directory layout, entry points, workflows, screeners, caches, or strategy rules.

- `Options-Selling` remains the source of the strict, point-in-time official borrowings assessment.
- `Swing-Trading-` may consume those official fields as a separate data layer.
- Yahoo Finance `debtToEquity` remains a supplementary leverage metric. It is never a substitute for total borrowings.
- Missing or ambiguous evidence is `PENDING_VERIFICATION`, never zero.
- Existing pipelines must continue to run when the shared dataset is absent.

## Artifact shape

Publish a versioned UTF-8 CSV named `shared_fundamentals_v1.csv`, one row per NSE symbol per `snapshot_as_of`. Keep the existing `fundamentals.csv` and `fundamentals_audit.csv` outputs unchanged; the shared file is an additive export.

### Required columns

| Column | Meaning |
|---|---|
| `schema_version` | Literal `1` |
| `snapshot_as_of` | Snapshot date, ISO `YYYY-MM-DD` |
| `symbol` | NSE equity symbol, uppercase |
| `company_name` | Issuer name from the security master |
| `company_type` | `BANK`, `NBFC`, `NON_BANK`, or `UNKNOWN` |
| `company_type_status` | `VERIFIED` or `PENDING_VERIFICATION` |
| `debt_to_equity` | Optional secondary metric; blank if unavailable |
| `debt_to_equity_source` | Source label for the secondary metric |
| `total_borrowings` | INR amount; blank when not established |
| `borrowings_status` | Status enum defined below |
| `reporting_period_end` | Financial statement period end, ISO date |
| `filing_published_at` | Public filing/broadcast date, ISO date |
| `retrieved_at` | UTC retrieval timestamp |
| `source_name` | Exchange / issuer source |
| `source_url` | Direct filing or statement URL |
| `consolidation_basis` | `CONSOLIDATED`, `STANDALONE`, or `UNKNOWN` |
| `xbrl_tags` | Exact tag names used; semicolon-separated |
| `xbrl_context_ids` | Exact context IDs used; semicolon-separated |
| `calculation_method` | `AGGREGATE_FACT`, `CURRENT_PLUS_NONCURRENT`, or `NONE` |
| `verification_notes` | Short reason or parser/coverage caveat |

## Borrowings status semantics

- `VERIFIED_ZERO`: valid official statement evidence establishes total borrowings exactly equal to zero.
- `VERIFIED_NONZERO`: valid official statement evidence establishes total borrowings greater than zero.
- `PENDING_VERIFICATION`: missing filing, missing fact, incomplete components, ambiguous context, unsupported tag, stale evidence, parser/download error, or uncertain company classification.
- `NOT_APPLICABLE_BANK`: bank status is independently verified. This is an exemption from the strategy's non-bank zero-borrowings test, not a claim that a bank has zero debt.

Do not infer zero from a blank, missing XBRL fact, absent tag, or failed download. NBFCs are non-banks for the current Options-Selling rule and do not receive the bank exemption.

## Evidence and calculation rules

1. Select only filings whose public availability date is on or before `snapshot_as_of`. For historical backtests, use only filings published on or before each historical signal date.
2. Record both reporting-period end and publication/broadcast date. A period end alone does not prove that information was public on that date.
3. Prefer a valid aggregate borrowings fact. Otherwise sum current and non-current borrowings only when both facts belong to the same issuer, reporting period, consolidation basis, and valid balance-sheet instant context.
4. Do not assume a particular XBRL `contextRef` string. Resolve contexts from the filing's context definitions and validate period/entity/consolidation consistency.
5. Keep source URL, exact tags, context IDs, retrieval timestamp, and calculation method for every verified result.
6. Company type must not be inferred solely from the issuer name containing the word `BANK`. Use a reliable classification source; uncertain classifications remain pending. NBFCs remain `NBFC` / non-bank.
7. Reject negative or internally inconsistent borrowings totals as unverified; do not coerce them to zero.
8. Preserve raw source/audit outputs alongside the normalized shared export.

## Current producer gaps to close before certifying rows

The current `prepare_paper_watchlist_data.py` implementation is not yet sufficient to certify this contract:

- `classify_company()` currently classifies by the substring `BANK` in the issuer name.
- `extract_total_borrowings()` currently accepts only `contextRef == "OneI"` and does not validate the XBRL context's entity, period, or consolidation details.
- The current output does not carry all required publication, retrieval, context, and calculation provenance fields into a normalized export.
- A missing NSE filing/XBRL fact currently remains null (correct fail-closed behaviour), but there is no independently verified fallback source yet.

Until these gaps are closed and tested, records that cannot meet the evidence rules must remain `PENDING_VERIFICATION`. Do not relabel existing nulls as zero.

## Minimal implementation sequence

1. Add an exporter and tests in the existing `Options-Selling` root; leave the current collector outputs and workflow stages intact.
2. Add the generated shared CSV to the existing watchlist artifact; do not create a new cache or replace existing artifacts.
3. Add an optional reader in `Swing-Trading-` that loads the shared CSV into a separate official-fundamentals mapping. Do not overwrite yfinance `debtToEquity`, `fund_data`, or existing screener fields.
4. Add a small optional call from the existing `main.py` only after a secure data-delivery route is configured. If the file is absent, log that official shared data is unavailable and continue the current pipeline unchanged.
5. Test both modes: shared file present and shared file absent.

## Data delivery constraint

`Options-Selling` is private while `Swing-Trading-` is public. Their current GitHub Actions caches are separate runner-local `/tmp` caches and are not a shared data store. Actions artifacts are also scoped to their originating repository and are retention-limited.

Do not make the dataset public or add a token assumption. Before enabling automatic cross-repository transfer, configure an explicitly authorized private shared data location or a narrowly scoped read/write credential. No secrets belong in code or committed files.

## Non-goals

- No repository restructuring, renaming, or migration.
- No replacement of either repository's existing collectors, caches, or workflows.
- No change to Contra/Momentum scoring or to Options-Selling's RSI/entry rules.
- No use of Yahoo debt-to-equity as proof of zero total borrowings.
- No live trading or broker order integration.

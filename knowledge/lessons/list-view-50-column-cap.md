# A list view returns its first 50 columns and silently drops the rest

Date: 2026-12-15. VCF Operations 9.0.2 and 9.1.1. Record:
`knowledge/context/api-surface/report_run_and_csv_export.md`.

## What happened

A sizing extract for a customer was authored as five list views of 71, 47,
87, 44 and 69 columns. All five validated, imported with
`imported=5 skipped=0 failed=0`, and read back with every column intact. The
first real report run produced a CSV in which the three wide views stopped
at column 50. The VM view had lost every CPU and memory statistic, which
was the point of the extract. Nothing said so: no error, no warning, no
marker in the CSV, and the report finished.

The same cut appears in the report CSV, in the internal view data export
and in the view render. The definition keeps all its columns; only the
output is cut. VMware's own "for CSV export" views stop at exactly 50.

## Lesson

- A list view carries at most 50 declared columns (the object name column
  is extra). Split a wider set across several views and report sections,
  most important columns first, and repeat the identifying columns in each
  part so rows can be joined.
- Import and read-back prove the definition, not the output. For anything
  meant to be exported, run the report and count the columns in the file.
- When checking a value extract, compare cells with the stats API. The
  header is the only unit label in a CSV and it is whatever the author
  typed; one header in this set said MB over a KB value.

Validation does not yet reject a view over 50 columns.

# Report runs and CSV export: API form, layout, limits, statistics, units

Measured 2026-12-15 on `devel` (VCF Ops 9.0.2) and `devel_9_1` (9.1.1) by
running `[VCF CF] OCVS Sizing Report` (five list-view sections, views of
71 / 47 / 87 / 44 / 69 columns, 30-day window) against compute cluster
`vcf-lab-mgmt-cl01` and against vSphere World, then recomputing values from
`/api/resources/{id}/stats`. Both versions behaved identically except where
noted. All generated reports were deleted afterwards.

## 1. List views stop at 50 data columns, everywhere

A list view returns only its **first 50 columns** (in definition order),
plus the implicit object-name column. Columns 51+ are dropped silently: no
error, no warning, no marker in the output, and import accepts the view.

| Surface | Result |
|---|---|
| `POST /api/reports` + `GET /api/reports/{id}/download?format=csv` | 50 data columns + `Name` |
| `GET /internal/views/{id}/data/export` (unsupported; needs `X-Ops-API-use-unsupported: true`) | 50 data columns |
| internal view render JSON (`viewsData[0].columns`) | 50 data columns |

The cut is per view, not per report: a 47- or 44-column view is complete;
71/87/69-column views lose 21/37/19 columns. Corroboration: VMware's own
vCommunity "for CSV export" list views
(`reference/references/operations_vcommunity/Management Pack/content/reports/View - Set 4.xml`,
e.g. "Report: Virtual Machines for CSV export") stop at exactly 50
attributes. Not stated in `reference/docs/vcf9/views-reports.md`.

**Authoring rule that follows:** a list view meant for export must have at
most 50 columns. Split wider sets across several views / report sections,
and put the columns that matter most first.

## 2. Running a report through the Suite API

    POST /suite-api/api/reports
    {"reportDefinitionId": "<def uuid>", "resourceId": "<subject uuid>"}
    -> 200, {"id": "<report uuid>", "status": "QUEUED", ...}
    GET /suite-api/api/reports/{id}     # QUEUED -> PROCESSING -> COMPLETED | COMPLETED_PARTIALLY
    GET /suite-api/api/reports/{id}/download?format=csv   (or pdf)
    DELETE /suite-api/api/reports/{id}  # 204, then GET -> 404

Traps:
- **`Accept: application/json` on the download returns 200 with a 0-byte
  body.** Send `Accept: */*` (or `text/csv` / `application/octet-stream`).
  The factory client's session default is `application/json`, so override
  it per call. Omitting `format` also returns 0 bytes.
- `format` is case-insensitive. The response carries
  `Content-Disposition: attachment;filename=<id>.CSV`.
- The status flips to `COMPLETED*` slightly before the file is readable.
  Poll until the download is non-empty.
- `COMPLETED_PARTIALLY` means one requested output format failed. For this
  report (csv + pdf) the CSV was always produced and the **PDF never was**
  (0 bytes) on either version and either subject. Other reports on the same
  instances produce ~900 KB PDFs. Cause not established; leading hypothesis
  is the 50-column landscape sections. Open.
- Docs: at most 10 generated reports are kept per definition; the 11th
  deletes the oldest (`views-reports.md`).
- Run time: cluster subject 6-7 s; vSphere World with 2,971 VMs on 9.1.1
  about 70 s.

## 3. CSV layout

- One file, all sections concatenated in report section order.
- Each section starts with a UTF-8 BOM and a header row; sections are
  separated by one blank line. A naive CSV reader sees the later BOMs as
  part of a header cell.
- No section title row: the view name does not appear. Identify sections by
  header.
- The first column is always `Name` (not declared in the view YAML). The
  headers after it are exactly the view `display_name`s in order (up to the
  50 cap).
- Line endings: CRLF after header rows, bare LF after data rows. All cells
  are quoted.
- **An empty value is `-`**, not an empty cell.
- Numbers: bare (no unit suffix), **with thousands separators**
  (`24,156.28`, `2,000`), trailing zeros trimmed, usually at most 2
  decimals (a few small values had 3 to 4). Integer-valued properties lose
  `.0`. Strip commas before parsing.

## 4. Scoping

| Subject | Cluster | Host | VM | Datastore | vSAN Cluster |
|---|---|---|---|---|---|
| `vcf-lab-mgmt-cl01` (both versions) | 1 | 5 | 30 | 7 | 1 |
| vSphere World, 9.0.2 | 3 | 10 | 107 | 12 | 1 |
| vSphere World, 9.1.1 | 9 | 106 | 2,377 | 116 | 7 |

On 9.1.1, 2,971 VM resources exist; the 594 absent rows are all
`NOT_EXISTING` objects, which the view's default "existing objects" setting
excludes. Every existing VM was present.

## 5. Row limits

A rendered list view carries `pagination-control size=500`, and the
`metadata` control carries `maxPointsCount=5000` and
`listTopResultSize=-1`.
- `listTopResultSize` is the UI "Top result count"; `-1` means no cap. It is
  the only documented row limit.
- `size=500` is the UI page size only; a report CSV with 2,377 rows was not
  truncated.
- `maxPointsCount 5000` does not cap the samples behind AVG/P95/MAX (values
  matched over 7,700+ samples).

## 6. How the view statistics are computed

AVG, MAX and PERCENTILE use the **raw 5-minute samples** (`/stats` with no
rollup). On 9.0.2 they matched to every printed digit for 25 cells; hourly
rollups would differ by up to 3x on MAX and P95.

PERCENTILE is an interpolated percentile of the sorted samples, but which
interpolation is **not settled**. On 9.0.2 with about 7,700 samples the
`(n+1)·p` estimator (`r = 0.95·(n+1)`, value
`s[floor(r)-1] + frac(r)·(s[floor(r)] - s[floor(r)-1])`) reproduced 6 cells
exactly. A second pass the same day found that on 9.1.1 with only 205
samples the `(n-1)·p + 1` estimator (`PERCENTILE.INC`) reproduced the cells
exactly and `(n+1)·p` was off by up to 40% on spiky disk throughput, while
on 9.0.2 at about 1,080 samples `(n+1)·p` still fitted better (5 of 34
cells off by more than 0.1%, against 17 with INC). Treat a recomputed P95
as agreeing when either estimator matches; at thousands of samples they
differ by a sample step at most. Nearest-rank differs by up to 3.5% on
spiky series.

A CURRENT column renders `-` when the key's last sample is stale: host and
cluster `cpu|totalCapacity_average` / `mem|totalCapacity_average` whose
last sample was about 50 minutes old rendered `-`, and a CURRENT cell can
lag the stats API by one sample when a sample lands during the run.

The window is relative, `now - 30 days` at generation time. Coverage is not
reported: the CSV does not say when statistics cover only part of the
window.

### Why 9.1.1 had only about 8 days of samples in a 30-day window

Measured (one `/stats` call, cluster `vcf-lab-mgmt-cl01`, `cpu|demandmhz`,
no rollup, 2026-11-15 11:21 to 2026-12-15 11:21 CST): 2,389 samples; first
at 11-15 11:23, last at 12-15 11:16. Gaps with no samples: 11-22 09:20 to
10:50 (1.5 h), 11-22 14:41 to 11-24 14:33 (47.9 h), 11-25 09:02 to 12-14
17:56 (464.9 h). Hourly rollups held 211 of 720 hours, so the gaps exist at
every resolution.

So it is not retention (5-minute data exists at the start of the window) and
not object age (samples from day one). The data was never collected during
the gaps. Inferred, not checked: `devel_9_1` or its collection was down for
about 19 days.

## 7. Units

- The view's `preferredUnitId` converts from the base unit. Verified:
  MHz -> GHz (/1000), KB -> GB (/1024²), an hz property -> GHz, a KB
  property -> GB. GB is binary (1024-based).
- A blank unit leaves the base-unit number untouched; **no auto-scaling**
  (blank-unit KBps keys came out as raw KBps).
- The header text is the only unit label in the CSV, and it is whatever the
  author typed. Wrong-header example: `config|memoryAllocation|reservation`
  carries KB (a 16 GB VM shows `11,010,048`; 8 GB VMs show `2,097,152` and
  `4,194,304`), but the first draft of the OCVS VM view labelled it
  `Memory Reservation (MB)`.
- `vsan|resync|bytesLeftToResync` was zero on both labs, so its conversion
  factor is unverified.

## 8. Lab data, not CSV behaviour, that shows up in the output

- VM `datastore|numberReadAveraged_average`: ~52 samples in 30 days, all 0,
  on both instances. Not a usable VM IOPS source here.
- Only 9.0.2 names the vSAN cluster object `vSAN Cluster()` and it has no
  `summary|clusterName` (CSV `-`); 8.18.7 and 9.1.1 name it
  `vSAN Cluster(<compute cluster>)` (9.1.1 also sets the property). Join
  key on all three: vCenter plus `configuration|vSAN|localDatastore`.
- Many VMs and hosts report power state `Unknown`; the CSV matches the
  property API.

## Reproduce

POST the report, poll for a non-empty CSV with `Accept: */*`, split the
file on blank lines and BOMs. For each object call
`GET /api/resources/{id}/stats?statKey=<k>&begin=<end-30d>&end=<generation time>`
(no rollup). Filter to the exact `statKey.key`: instanced keys such as
`virtualDisk:scsi0:0|read_average` come back in the same response. Apply
the view's unit factor, then compute the mean, the max and the `(n+1)p`
percentile.

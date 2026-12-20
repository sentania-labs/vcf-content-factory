# [VCF CF] OCVS Sizing - vSAN Capacity and Config 30 Day

- **Type:** view
- **Slug:** ocvs-sizing-vsan-capacity-config
- **Authored YAML:** views/ocvs_sizing_vsan_capacity_config.yaml (42 columns)
- **Date:** 2026-12-15
- **Status:** drafted

## Initial prompt

> Relayed by the lab-admin workspace on the owner's instruction, 2026-12-15:
>
> "Scott wants a VCF Operations report a customer can import and export to CSV: 30 days of data for one or more selected clusters, covering cluster, host, VM, datastore and vSAN cluster level CPU, memory and storage usage, contention, IOPS, throughput and latency, plus the capacity and inventory facts. It feeds an OCVS sizing model (fewer hosts, or VMs from vSAN to block storage). The customer runs it; Operations is probably 8.18 but unknown, so it has to import and run on 8.18 and 9.x and must not depend on add-on management packs. [...] Two things a report can do that the API pull cannot, if they are feasible: per-object 30-day stats in one row (avg, p95 or p99, max) and a per-VM row with sizing plus peak IOPS and throughput for block volume sizing. Raw 5-minute series stay with the API pull, so the report does not need to carry them."
>
> Follow-up: "five views plus the report [...] put a cluster name column on every row either way."

## Vision

Revised 2026-12-15 after a measured report run: a list view returns only its first 50 declared columns, so no view may declare more than 50 and the wide extracts are split in two. Statistics are computed over the raw 5-minute samples that exist in the last 30 days (fewer days of 5-minute data means the statistic covers only those days); empty values render as `-`; the first CSV column is always `Name`.

Subject: `VirtualAndPhysicalSANAdapter` / `VirtualSANDCCluster`.

First columns: vCenter (`summary|parentVcenter`), Datacenter (`summary|parentDatacenter`), vSAN Datastore MOID (`configuration|vSAN|localDatastore`), then compute cluster name (`summary|clusterName`; 9.1 only). The two vSAN views join on vCenter plus vSAN Datastore MOID (unique within a vCenter; present on 8.18, 9.0, 9.1). The object Name is `vSAN Cluster(<compute cluster>)` on 8.18 and 9.1; only on 9.0.2 is it `vSAN Cluster()` with no property naming the cluster, so there run one cluster at a time (the Datastore view has no MOID column, so it cannot be used for the match).

Current + 30-day AVG + MAX: `vsan|diskSpace|totalDiskSpace`, `vsan|diskSpace|usedDiskSpace`, `vsan|diskSpace|diskSpaceUsed`, `vsan|diskSpace|usableCapacity`, `vsan|dedupCompressOverview|usedBefore`, `vsan|dedupCompressOverview|usedAfter`, `vsan|dedupCompressOverview|ratio`, `vsan|dpSnapshotUsageOverview|dpSnapshotUsage`.

Current only: `vsan|diskSpace|effectiveTotalCapacity`, `effectiveUsedCapacity`, `effectiveFreeCapacity`, `effectiveProvisionedCapacity` (not defined on 9.0.2: must degrade to empty cells), `vsan|slackSpace|hostRebuildCapacity`, `vsan|slackSpace|minSpaceRequiredForVsanOp`.

Properties (recon saw `configuration|vSAN|...` in object data and lowercase `configuration|vsan|...` in describe; use the casing stock content uses and report which you chose): `configuration|vSAN|vsanEsaConfig`, `vSANConfiguration`, `stretchedCluster`, `deduplicationAndCompressionEnabled`, `encryption`, `dataInTransitEncryption`, `reservations|operationsReserve`, `reservations|hostRebuildReserve`, `capacityThresholds|warningThreshold`, `capacityThresholds|errorThreshold`, and `vsan|WhatIfDefaultPolicy|vSANClusterDefaultPolicyName`.

Split from the former single vSAN Cluster view; performance is in `[VCF CF] OCVS Sizing - vSAN Performance 30 Day`.

Shared constraints for all five views and the report (recon 2026-12-15 on 9.0.2 and 9.1.1, `knowledge/context/investigations/recon_log.md`):

- Stock vCenter (`VMWARE`) and vSAN (`VirtualAndPhysicalSANAdapter`) adapters only. No super metrics (no history at a customer on day one). No `vCommunity|` or other add-on keys.
- One row per object. Time window: last 30 days. Each performance key gets three columns: 30-day average (AVG), 95th percentile (PERCENTILE 95) and maximum (MAX). Capacity keys get current value, 30-day average and 30-day max. Inventory facts are CURRENT property columns.
- Read and write stay separate columns; nothing is summed.
- Column headers name the statistic and the unit, e.g. "CPU Demand Avg (MHz)", so a CSV is readable without the view.
- No thresholds or colours: this is a data extract.
- A key that an instance does not define must leave an empty cell, not break the import (several vSAN keys are absent on 9.0.2 and probably 8.18).
- Left out by design: per-virtual-disk rows, JSON-valued properties (DRS affinity rules), hosts connected / in maintenance on the cluster (no key), time series.
- The key list is the customer handoff's sections 4.1 and 4.2 (statKeys per object type and inventory fields); the exact keys for this view are listed below.

# [VCF CF] OCVS Sizing - Datastore 30 Day

- **Type:** view
- **Slug:** ocvs-sizing-datastore
- **Authored YAML:** views/ocvs_sizing_datastore.yaml
- **Date:** 2026-12-15
- **Status:** drafted

## Initial prompt

> Relayed by the lab-admin workspace on the owner's instruction, 2026-12-15:
>
> "Scott wants a VCF Operations report a customer can import and export to CSV: 30 days of data for one or more selected clusters, covering cluster, host, VM, datastore and vSAN cluster level CPU, memory and storage usage, contention, IOPS, throughput and latency, plus the capacity and inventory facts. It feeds an OCVS sizing model (fewer hosts, or VMs from vSAN to block storage). The customer runs it; Operations is probably 8.18 but unknown, so it has to import and run on 8.18 and 9.x and must not depend on add-on management packs. [...] Two things a report can do that the API pull cannot, if they are feasible: per-object 30-day stats in one row (avg, p95 or p99, max) and a per-VM row with sizing plus peak IOPS and throughput for block volume sizing. Raw 5-minute series stay with the API pull, so the report does not need to carry them."
>
> Follow-up: "five views plus the report [...] put a cluster name column on every row either way."

## Vision

Revised 2026-12-15 after a measured report run: a list view returns only its first 50 declared columns, so no view may declare more than 50; this one declares 44. Statistics are computed over the raw 5-minute samples that exist in the last 30 days (fewer days of 5-minute data means the statistic covers only those days); empty values render as `-`; the first CSV column is always `Name`.


Subject: `VMWARE` / `Datastore`.

First columns: datastore name, type (`summary|type`), datacenter (`summary|parentDatacenter`). A datastore has no cluster property on any version, so there is no cluster column: the cluster is the object the report is run on, and a shared datastore correctly appears under every cluster that mounts it. Say this in the view description.

Current + 30-day AVG + MAX: `capacity|total_capacity`, `capacity|used_space`, `capacity|available_space`, `capacity|provisioned`, `capacity|consumer_provisioned`, `diskspace|snapshot`.

AVG / P95 / MAX over 30 days: `datastore|numberReadAveraged_average`, `datastore|numberWriteAveraged_average`, `datastore|read_average`, `datastore|write_average`, `datastore|totalReadLatency_average`, `datastore|totalWriteLatency_average`.

Properties / current: `summary|diskCapacity`, `summary|accessible`, `datastore|hostcount`, metrics `summary|total_number_hosts`, `summary|total_number_vms`, `summary|total_number_clusters`.

A vSAN datastore has no `datastore|*` performance keys (its performance is on the vSAN cluster row); its performance cells are empty and the description says so.

Shared constraints for all five views and the report (recon 2026-12-15 on 9.0.2 and 9.1.1, `knowledge/context/investigations/recon_log.md`):

- Stock vCenter (`VMWARE`) and vSAN (`VirtualAndPhysicalSANAdapter`) adapters only. No super metrics (no history at a customer on day one). No `vCommunity|` or other add-on keys.
- One row per object. Time window: last 30 days. Each performance key gets three columns: 30-day average (AVG), 95th percentile (PERCENTILE 95) and maximum (MAX). Capacity keys get current value, 30-day average and 30-day max. Inventory facts are CURRENT property columns.
- Read and write stay separate columns; nothing is summed.
- Column headers name the statistic and the unit, e.g. "CPU Demand Avg (MHz)", so a CSV is readable without the view.
- No thresholds or colours: this is a data extract.
- A key that an instance does not define must leave an empty cell, not break the import (several vSAN keys are absent on 9.0.2 and probably 8.18).
- Left out by design: per-virtual-disk rows, JSON-valued properties (DRS affinity rules), hosts connected / in maintenance on the cluster (no key), time series.
- The key list is the customer handoff's sections 4.1 and 4.2 (statKeys per object type and inventory fields); the exact keys for this view are listed below.

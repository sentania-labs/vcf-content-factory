# [VCF CF] OCVS Sizing - Host 30 Day

- **Type:** view
- **Slug:** ocvs-sizing-host
- **Authored YAML:** views/ocvs_sizing_host.yaml
- **Date:** 2026-12-15
- **Status:** drafted

## Initial prompt

> Relayed by the lab-admin workspace on the owner's instruction, 2026-12-15:
>
> "Scott wants a VCF Operations report a customer can import and export to CSV: 30 days of data for one or more selected clusters, covering cluster, host, VM, datastore and vSAN cluster level CPU, memory and storage usage, contention, IOPS, throughput and latency, plus the capacity and inventory facts. It feeds an OCVS sizing model (fewer hosts, or VMs from vSAN to block storage). The customer runs it; Operations is probably 8.18 but unknown, so it has to import and run on 8.18 and 9.x and must not depend on add-on management packs. [...] Two things a report can do that the API pull cannot, if they are feasible: per-object 30-day stats in one row (avg, p95 or p99, max) and a per-VM row with sizing plus peak IOPS and throughput for block volume sizing. Raw 5-minute series stay with the API pull, so the report does not need to carry them."
>
> Follow-up: "five views plus the report [...] put a cluster name column on every row either way."

## Vision

Revised 2026-12-15 after a measured report run: a list view returns only its first 50 declared columns, so no view may declare more than 50; this one declares 47. Statistics are computed over the raw 5-minute samples that exist in the last 30 days (fewer days of 5-minute data means the statistic covers only those days); empty values render as `-`; the first CSV column is always `Name`.


Subject: `VMWARE` / `HostSystem`.

First columns: host name, cluster name (`summary|parentCluster`).

AVG / P95 / MAX over 30 days: `cpu|demandmhz`, `cpu|usagemhz_average`, `cpu|capacity_contentionPct`, `cpu|coreUtilization_average`, `mem|host_demand`, `mem|consumed_average`, `mem|active_average`, `mem|vmmemctl_average`, `mem|swapout_average`.

Current only: `cpu|capacity_provisioned`, `cpu|totalCapacity_average`, `cpu|corecount_provisioned`, `mem|totalCapacity_average`, `mem|host_usable`; 30-day AVG of `sys|poweredOn` (share of the window the host was up).

Properties: `runtime|connectionState`, `runtime|maintenanceState`, `runtime|powerState`, `hardware|vendor`, `hardware|vendorModel`, `cpu|numCpuSockets`, `hardware|cpuInfo|numCpuCores`, `hardware|cpuInfo|hz`, `config|hyperThread|available`, `config|hyperThread|active`, `hardware|memorySize`, `summary|version`, `sys|build`.

Shared constraints for all five views and the report (recon 2026-12-15 on 9.0.2 and 9.1.1, `knowledge/context/investigations/recon_log.md`):

- Stock vCenter (`VMWARE`) and vSAN (`VirtualAndPhysicalSANAdapter`) adapters only. No super metrics (no history at a customer on day one). No `vCommunity|` or other add-on keys.
- One row per object. Time window: last 30 days. Each performance key gets three columns: 30-day average (AVG), 95th percentile (PERCENTILE 95) and maximum (MAX). Capacity keys get current value, 30-day average and 30-day max. Inventory facts are CURRENT property columns.
- Read and write stay separate columns; nothing is summed.
- Column headers name the statistic and the unit, e.g. "CPU Demand Avg (MHz)", so a CSV is readable without the view.
- No thresholds or colours: this is a data extract.
- A key that an instance does not define must leave an empty cell, not break the import (several vSAN keys are absent on 9.0.2 and probably 8.18).
- Left out by design: per-virtual-disk rows, JSON-valued properties (DRS affinity rules), hosts connected / in maintenance on the cluster (no key), time series.
- The key list is the customer handoff's sections 4.1 and 4.2 (statKeys per object type and inventory fields); the exact keys for this view are listed below.

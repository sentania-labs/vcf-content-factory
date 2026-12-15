# [VCF CF] OCVS Sizing - Cluster 30 Day

- **Type:** view
- **Slug:** ocvs-sizing-cluster
- **Authored YAML:** views/ocvs_sizing_cluster.yaml
- **Date:** 2026-12-15
- **Status:** drafted

## Initial prompt

> Relayed by the lab-admin workspace on the owner's instruction, 2026-12-15:
>
> "Scott wants a VCF Operations report a customer can import and export to CSV: 30 days of data for one or more selected clusters, covering cluster, host, VM, datastore and vSAN cluster level CPU, memory and storage usage, contention, IOPS, throughput and latency, plus the capacity and inventory facts. It feeds an OCVS sizing model (fewer hosts, or VMs from vSAN to block storage). The customer runs it; Operations is probably 8.18 but unknown, so it has to import and run on 8.18 and 9.x and must not depend on add-on management packs. [...] Two things a report can do that the API pull cannot, if they are feasible: per-object 30-day stats in one row (avg, p95 or p99, max) and a per-VM row with sizing plus peak IOPS and throughput for block volume sizing. Raw 5-minute series stay with the API pull, so the report does not need to carry them."
>
> Follow-up: "five views plus the report [...] put a cluster name column on every row either way."

## Vision

Subject: `VMWARE` / `ClusterComputeResource`.

First column: cluster name (the resource name).

AVG / P95 / MAX over 30 days: `cpu|demandmhz`, `cpu|usagemhz_average`, `cpu|capacity_contentionPct`, `mem|host_demand`, `mem|consumed_average`, `mem|active_average`, `mem|host_contentionPct`, `mem|vmmemctl_average`, `mem|swapout_average`, `mem|reservedCapacity_average`.

Current + 30-day AVG + MAX: `summary|total_number_hosts`, `summary|number_running_hosts`, `summary|total_number_vms`, `summary|number_running_vms`, `cpu|vcpus_allocated_on_all_powered_on_vms`, `diskspace|total_capacity`, `diskspace|total_usage`, `diskspace|total_provisioned`, `diskspace|snapshot`.

Current only (capacity): `cpu|capacity_provisioned`, `cpu|haTotalCapacity_average`, `cpu|corecount_provisioned`, `mem|totalCapacity_average`, `mem|host_usable`, `mem|haTotalCapacity_average`.

Properties: `configuration|dasConfig|enabled`, `configuration|dasConfig|admissionControlEnabled`, `configuration|dasConfig|admissionControlPolicyId`, `configuration|dasConfig|cpuFailoverPercent`, `configuration|dasConfig|memFailoverPercent`, metric `configuration|dasConfig|failoverLevel`, `configuration|drsConfig|enabled`, `configuration|drsConfig|defaultVmBehavior`.

Shared constraints for all five views and the report (recon 2026-12-15 on 9.0.2 and 9.1.1, `knowledge/context/investigations/recon_log.md`):

- Stock vCenter (`VMWARE`) and vSAN (`VirtualAndPhysicalSANAdapter`) adapters only. No super metrics (no history at a customer on day one). No `vCommunity|` or other add-on keys.
- One row per object. Time window: last 30 days. Each performance key gets three columns: 30-day average (AVG), 95th percentile (PERCENTILE 95) and maximum (MAX). Capacity keys get current value, 30-day average and 30-day max. Inventory facts are CURRENT property columns.
- Read and write stay separate columns; nothing is summed.
- Column headers name the statistic and the unit, e.g. "CPU Demand Avg (MHz)", so a CSV is readable without the view.
- No thresholds or colours: this is a data extract.
- A key that an instance does not define must leave an empty cell, not break the import (several vSAN keys are absent on 9.0.2 and probably 8.18).
- Left out by design: per-virtual-disk rows, JSON-valued properties (DRS affinity rules), hosts connected / in maintenance on the cluster (no key), time series.
- The key list is the customer handoff's sections 4.1 and 4.2 (statKeys per object type and inventory fields); the exact keys for this view are listed below.

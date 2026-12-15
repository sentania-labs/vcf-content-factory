# [VCF CF] OCVS Sizing Report

- **Type:** report
- **Slug:** ocvs-sizing-report
- **Authored YAML:** reports/ocvs_sizing_report.yaml
- **Date:** 2026-12-15
- **Status:** drafted

## Initial prompt

> Relayed by the lab-admin workspace on the owner's instruction, 2026-12-15:
>
> "Scott wants a VCF Operations report a customer can import and export to CSV: 30 days of data for one or more selected clusters, covering cluster, host, VM, datastore and vSAN cluster level CPU, memory and storage usage, contention, IOPS, throughput and latency, plus the capacity and inventory facts. It feeds an OCVS sizing model (fewer hosts, or VMs from vSAN to block storage). The customer runs it; Operations is probably 8.18 but unknown, so it has to import and run on 8.18 and 9.x and must not depend on add-on management packs."
>
> Follow-up: "five views plus the report [...] put a cluster name column on every row either way."

## Vision

A report template a customer runs against one compute cluster to get the five OCVS sizing views as CSV.

- Subject types: `VMWARE` / `ClusterComputeResource` first; also Datacenter, the vCenter adapter instance and vSphere World so several clusters can be covered in one run (host, VM and vSAN rows carry their cluster name; datastores have no cluster property on any version).
- Sections, in order: the five views `[VCF CF] OCVS Sizing - Cluster 30 Day`, `... - Host 30 Day`, `... - VM 30 Day`, `... - Datastore 30 Day`, `... - vSAN Cluster 30 Day`. No cover page or table of contents: they add nothing to a CSV.
- Output formats: csv and pdf (csv is the deliverable).
- Must import on 8.18 and 9.x: use only template features at or below the measured 8.18 floor.
- The description tells the customer: run on the target cluster, choose CSV, the statistics cover the last 30 days over whatever sample resolution Operations still retains, empty cells mean not collected.

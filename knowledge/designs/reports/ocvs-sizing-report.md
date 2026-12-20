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

A report template a customer runs against one compute cluster to get the OCVS sizing data as CSV.

- Subject types: `VMWARE` / `ClusterComputeResource` first; also Datacenter, the vCenter adapter instance and vSphere World so several clusters can be covered in one run (host, VM and vSAN rows carry their cluster name; datastores have no cluster property on any version).
- Sections, in order, all View, Landscape, colorize false: nine views, because a list view outputs only its first 50 columns (`knowledge/lessons/list-view-50-column-cap.md`), so the original cluster, VM and vSAN views were split. Each is `[VCF CF] OCVS Sizing - <name> 30 Day`: 1 Cluster Performance, 2 Cluster Capacity and Config, 3 Host, 4 VM Config and Capacity, 5 VM CPU and Memory, 6 VM Storage Performance, 7 Datastore, 8 vSAN Performance, 9 vSAN Capacity and Config. No cover page or table of contents: they add nothing to a CSV.
- Output formats: csv only. A real run measured that with csv + pdf every run ended COMPLETED_PARTIALLY and the PDF was 0 bytes on 9.0.2 and 9.1.1; the CSV is the deliverable.
- Must import on 8.18 and 9.x: use only template features at or below the measured 8.18 floor.
- The description tells the customer to run on the target cluster and choose CSV, and states the measured CSV shape: one file, the nine sections one after another in the order above, each with its own header row and a blank line between them, no section titles, first column `Name`, an empty value is `-`, numbers carry thousands separators and no unit (the unit is in the header), statistics cover the 5-minute samples that exist in the last 30 days.

- The three VM sections (4, 5, 6) join on vCenter plus VM MOID (their first two columns), not on Name: VM names are not unique. Each carries `summary|parentVcenter` and `summary|MOID`; the MOID is unique within one vCenter.

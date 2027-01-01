# [VCF CF] Morning Coffee - VM Disk Latency

- **Type:** view
- **Slug:** morning-coffee-vm-disk-latency
- **Authored YAML:** content/views/morning_coffee_vm_disk_latency.yaml
- **Date:** 2026-12-31
- **Status:** drafted

## Initial prompt

Derived requirement, 2026-12-31. Parent request: rebuild of the
"[VCF CF] Morning Coffee" dashboard; verbatim prompt and the approved
wireframe are in knowledge/designs/dashboards/morning-coffee.md
(mock: knowledge/designs/dashboards/morning-coffee.html, plan-mode
approved 2026-12-31). Recon: knowledge/context/investigations/recon_log.md,
entry "2026-12-31: [VCF CF] Morning Coffee dashboard rebuild recon".

## Vision

- List view, subject VMWARE VirtualMachine, top 10 by write latency, MAX over
  the last 24 hours.
- Columns: VM, Read ms
  (`virtualDisk:Aggregate of all instances|totalReadLatency_average`), Write ms
  (`virtualDisk:Aggregate of all instances|totalWriteLatency_average`), bounds
  15 / 30 / 50 on both, Cluster, vCenter.
- Pinned to VMWARE / vSphere World on the dashboard, so it must render with the
  World as its resource (subject kind below, reached by traversal).

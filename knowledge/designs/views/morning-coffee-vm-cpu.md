# [VCF CF] Morning Coffee - VM CPU

- **Type:** view
- **Slug:** morning-coffee-vm-cpu
- **Authored YAML:** content/views/morning_coffee_vm_cpu.yaml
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

- List view, subject VMWARE VirtualMachine, top 10 by CPU ready, each metric
  the MAX over the last 24 hours.
- Columns: VM, Ready % (`cpu|readyPct`, bounds 2.5 / 5 / 10), Co-stop %
  (`cpu|costopPct`), Cluster (`summary|parentCluster`), vCenter
  (`summary|parentVcenter`).
- Pinned to VMWARE / vSphere World on the dashboard, so it must render with the
  World as its resource (subject kind below, reached by traversal).

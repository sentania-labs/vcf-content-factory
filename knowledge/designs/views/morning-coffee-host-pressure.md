# [VCF CF] Morning Coffee - Host Pressure

- **Type:** view
- **Slug:** morning-coffee-host-pressure
- **Authored YAML:** content/views/morning_coffee_host_pressure.yaml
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

- List view, subject VMWARE HostSystem, top 10 by CPU demand, MAX over the
  last 24 hours.
- Columns: Host, CPU Demand % (`cpu|demandPct`), Mem Used %
  (`mem|usage_average`), Dropped % (`net:Aggregate of all instances|droppedPct`,
  a percent, not a packet count), Cluster.
- Pinned to VMWARE / vSphere World on the dashboard, so it must render with the
  World as its resource (subject kind below, reached by traversal).

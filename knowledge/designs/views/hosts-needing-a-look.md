# [VCF CF] Hosts Needing a Look

- **Type:** view
- **Slug:** hosts-needing-a-look
- **Authored YAML:** content/views/hosts_needing_a_look.yaml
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

- List view, subject VMWARE HostSystem. Rows only when a host is not normal:
  subject filter `runtime|connectionState` is not `connected` OR
  `runtime|maintenanceState` is not `notInMaintenance` OR `sys|uptime_latest`
  below 86400 (view subject filters support OR groups).
- Columns: Host name, Cluster (`summary|parentCluster`), Connection
  (`runtime|connectionState`), Maintenance (`runtime|maintenanceState`),
  Uptime (days) (`sys|uptime_latest` seconds, shown as days).
- An empty list is the good answer.
- Pinned to VMWARE / vSphere World on the dashboard, so it must render with the
  World as its resource (subject kind below, reached by traversal).

# [VCF CF] Hosts Rebooted in 24h (Count)

- **Type:** supermetric
- **Slug:** hosts-rebooted-in-24h-count
- **Authored YAML:** content/supermetrics/hosts_rebooted_in_24h_count.yaml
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

- vSphere World super metric: COUNT of VMWARE HostSystem descendants with
  `sys|uptime_latest` (seconds) below 86400.
- Simulator hosts report no uptime and are not counted.
- Scoreboard tile 4, bounds: 0 green, 1 or more yellow.
- Assigned to VMWARE / vSphere World; enabled in the default policy at install.

# [VCF CF] Datastores Over 85% Used (Count)

- **Type:** supermetric
- **Slug:** datastores-over-85-pct-used-count
- **Authored YAML:** content/supermetrics/datastores_over_85_pct_used_count.yaml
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

- vSphere World super metric: COUNT of VMWARE Datastore descendants with
  `capacity|usedSpacePct` above 85.
- Scoreboard tile 6, bounds: 0 green, 1 or more yellow.
- Assigned to VMWARE / vSphere World; enabled in the default policy at install.

# [VCF CF] Clusters Under 30 Days Remaining (Count)

- **Type:** supermetric
- **Slug:** clusters-under-30-days-remaining-count
- **Authored YAML:** content/supermetrics/clusters_under_30_days_remaining_count.yaml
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

- vSphere World super metric: COUNT of VMWARE ClusterComputeResource
  descendants with `OnlineCapacityAnalytics|timeRemaining` (days, capped at
  366) below 30. Same key on 8.18.7, 9.0.2, 9.1.1 and 9.1.2.
- Scoreboard tile 5, bounds: 0 green, 1 or more orange.
- Assigned to VMWARE / vSphere World; enabled in the default policy at install.

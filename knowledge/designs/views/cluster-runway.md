# [VCF CF] Cluster Runway

- **Type:** view
- **Slug:** cluster-runway
- **Authored YAML:** content/views/cluster_runway.yaml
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

- List view, subject VMWARE ClusterComputeResource, all clusters, least time
  remaining first.
- Columns: Cluster, Days Left (`OnlineCapacityAnalytics|timeRemaining`, bounds
  red under 30, yellow under 90), CPU days
  (`OnlineCapacityAnalytics|cpu|demand|timeRemaining`), Mem days
  (`OnlineCapacityAnalytics|mem|demand|timeRemaining`), Disk days
  (`OnlineCapacityAnalytics|diskspace|demand|timeRemaining`), Capacity left %
  (`OnlineCapacityAnalytics|capacityRemainingPercentage`), vCenter.
- There is no constraint key; the three per-resource day counts show which
  resource is short.
- Pinned to VMWARE / vSphere World on the dashboard, so it must render with the
  World as its resource (subject kind below, reached by traversal).

# [VCF CF] Datastores Filling

- **Type:** view
- **Slug:** datastores-filling
- **Authored YAML:** content/views/datastores_filling.yaml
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

- List view, subject VMWARE Datastore, only datastores over 75 % used, most
  used first.
- Columns: Datastore, Used % (`capacity|usedSpacePct`, bounds 75 / 85 / 90),
  Free (GB) (`capacity|available_space`), Days Left
  (`OnlineCapacityAnalytics|timeRemaining`).
- Pinned to VMWARE / vSphere World on the dashboard, so it must render with the
  World as its resource (subject kind below, reached by traversal).

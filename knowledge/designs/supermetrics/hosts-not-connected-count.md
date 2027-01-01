# [VCF CF] Hosts Not Connected (Count)

- **Type:** supermetric
- **Slug:** hosts-not-connected-count
- **Authored YAML:** content/supermetrics/hosts_not_connected_count.yaml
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

- vSphere World super metric: COUNT of VMWARE HostSystem descendants whose
  property `runtime|connectionState` is not `connected`
  (`where="runtime|connectionState !equals connected"`, single string
  condition, no `&&`, never `contains`, which would match `disconnected`).
- Count the property itself: a disconnected host may stop reporting numeric
  metrics.
- Observed value on all hosts today: `connected`. `disconnected` and
  `notResponding` are the vSphere enum values (inferred).
- Should publish 0, not no data, when every host is connected.
- Scoreboard tile 2, bounds: 0 green, 1 or more orange.
- Assigned to VMWARE / vSphere World; enabled in the default policy at install.

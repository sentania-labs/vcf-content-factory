# [VCF CF] Morning Coffee

- **Type:** dashboard
- **Slug:** morning-coffee
- **Authored YAML:** content/dashboards/morning_coffee.yaml
- **Date:** 2026-12-31 (rebuild; original brainstorm 2026-12-18)
- **Status:** drafted (mock approved in plan mode 2026-12-31)

## Initial prompt

The original request of about 2026-12-18 is lost: the session's checkout was
destroyed on 2026-12-27 before anything but the brainstorm mock was saved
outside it. The brainstorm survives as
`morning-coffee-brainstorm-2026-12-18.html`, recovered from a file share on
2026-12-31. The rebuild was requested on 2026-12-31:

> can you reconstruct the dashboard from that mockup? and use it to validate the behavior across versions?

Context from the same session, same user:

> Another high prioirty is the 9.1.2 vsphere world pin differences (I can't recall exactly) vs. 9.1.1 and previous - that requires investigation.

> it was a right sizing ashboard and had a number of scoreboard widgets at the top.

> the dashbaord was named: morning-coffee.html (the mockup anyways)

## Vision

- A one-minute morning triage page for a VCF Operations admin, read top to
  bottom: am I blind, what broke overnight, who is hurting, what is creeping
  up, what is untidy. In every list an empty widget is the good answer.
- Whole fleet, no picker. Every widget except the heatmap is pinned to
  VMWARE / vSphere World.
- Second purpose: installed on 8.18.7, 9.0.2, 9.1.1 and 9.1.2 to record how
  World pins on Scoreboard, AlertList, AlertVolume and View widgets behave on
  each version. Background:
  `knowledge/context/investigations/2026-12-31-world-pin-9-1-2-vs-earlier.md`.
- Keys are from recon of 2026-12-31 (`recon_log.md`), not from the brainstorm.

## Departures from the brainstorm

| Brainstorm | Rebuild | Reason |
|---|---|---|
| Critical alerts active (fleet) | vSphere critical alerts | the World count and a World-pinned list see vSphere objects only |
| New Since Yesterday (24 h) | Active Critical and Immediate Alerts | AlertList has no started-in-last-24-h option yet |
| Standing Platform Items (AlertList) | dropped; Snapshots takes the row | those alerts sit on objects outside vSphere World |
| Heatmap colour = worst ready over 24 h | current `cpu|max_cpu_ready` | heatmaps show current values only |
| Click a cluster to filter the four lists | no interaction | a list fed by a click cannot also be World-pinned |
| Runway: Constraint, CPU Left %, Mem Left % | CPU / Mem / Disk days left, overall capacity left % | no constraint key; per-resource percentage keys never have data |
| Datastores: Growth 7 d | dropped | no built-in key; super metrics have no time offset |
| Snapshots older than 3 days, oldest first | existing view unchanged | reuse; Age is an instanced column and cannot be the sort |

## Wireframe

12-column grid. Rows started as in the mock (`morning-coffee.html`); Alert
Volume was raised from 3 to 6 rows on 2027-01-01 because it clipped on 9.1.1
and 9.1.2, the alert list grew to match, and the rows below moved down 3.

| # | Widget title | Type | Col / span | Row / span | Subject and source | Pin |
|---|---|---|---|---|---|---|
| 1 | Fleet Right Now | Scoreboard | 1 / 12 | 2 / 3 | vSphere World: `System Attributes|alert_count_critical`; SMs `[VCF CF] Hosts Not Connected (Count)`, `[VCF CF] Hosts in Maintenance (Count)`, `[VCF CF] Hosts Rebooted in 24h (Count)`, `[VCF CF] Clusters Under 30 Days Remaining (Count)`, `[VCF CF] Datastores Over 85% Used (Count)` | self-provider, pin vSphere World (renderer default; `pin_resource` not set) |
| 2 | Active Critical and Immediate Alerts | AlertList | 1 / 7 | 6 / 10 | criticality Critical + Immediate, status active, default grouping | `pin_to_world`, depth 10, self + children |
| 3 | Alert Volume, 7 Days | AlertVolume | 8 / 5 | 6 / 6 | fixed 7 days | vSphere World |
| 4 | Hosts Needing a Look | View (new) `[VCF CF] Hosts Needing a Look` | 8 / 5 | 12 / 4 | HostSystem: `summary|parentCluster`, `runtime|connectionState`, `runtime|maintenanceState`, `sys|uptime_latest` as days; filter not connected OR in maintenance OR uptime under 1 day | vSphere World |
| 5 | Clusters: VM Count and Worst VM CPU Ready | Heatmap | 1 / 12 | 17 / 4 | ClusterComputeResource: size `summary|total_number_vms`, colour `cpu|max_cpu_ready`, bounds 2.5 / 5 / 10 | none (all objects of kind) |
| 6 | VM CPU | View (new) `[VCF CF] Morning Coffee - VM CPU` | 1 / 3 | 21 / 7 | VirtualMachine: `cpu|readyPct`, `cpu|costopPct`, 24 h max, top 10 by ready; cluster, vCenter | vSphere World |
| 7 | VM Memory | View (new) `[VCF CF] Morning Coffee - VM Memory` | 4 / 3 | 21 / 7 | VirtualMachine: `mem|host_contentionPct`, `mem|swapped_average` as MB, 24 h max, top 10 by contention | vSphere World |
| 8 | VM Disk Latency | View (new) `[VCF CF] Morning Coffee - VM Disk Latency` | 7 / 3 | 21 / 7 | VirtualMachine: `virtualDisk:Aggregate of all instances|totalReadLatency_average`, `...|totalWriteLatency_average`, 24 h max, top 10 by write; bounds 15 / 30 / 50 | vSphere World |
| 9 | Host Pressure | View (new) `[VCF CF] Morning Coffee - Host Pressure` | 10 / 3 | 21 / 7 | HostSystem: `cpu|demandPct`, `mem|usage_average`, `net:Aggregate of all instances|droppedPct`, 24 h max, top 10 by CPU demand | vSphere World |
| 10 | Cluster Runway | View (new) `[VCF CF] Cluster Runway` | 1 / 4 | 29 / 6 | ClusterComputeResource: `OnlineCapacityAnalytics|timeRemaining`, `...|cpu|demand|timeRemaining`, `...|mem|demand|timeRemaining`, `...|diskspace|demand|timeRemaining`, `...|capacityRemainingPercentage`; least time first; bounds 30 / 90 | vSphere World |
| 11 | Datastores Filling | View (new) `[VCF CF] Datastores Filling` | 5 / 4 | 29 / 6 | Datastore: `capacity|usedSpacePct`, `capacity|available_space`, `OnlineCapacityAnalytics|timeRemaining`; filter used over 75 %; most used first; bounds 75 / 85 / 90 | vSphere World |
| 12 | vSAN Clusters | View (existing) `[VCF CF] vSAN Cluster Health & Resync` | 9 / 4 | 29 / 6 | unchanged | vSphere World |
| 13 | VM Snapshots | View (existing) `[VCF CF] VM Snapshot Inventory` | 1 / 12 | 36 / 6 | unchanged | vSphere World |

Interactions: none.

## Known constraints

- Simulator-backed objects report no co-stop, memory contention, disk latency
  or uptime, so the lists cover real VMs and hosts only.
- devel 9.0.2 has no vSAN cluster; widget 12 is empty there for inventory
  reasons.
- The three devel instances had stopped collecting vSphere data on
  2026-12-21; 24 h lists are empty there until collection resumes.
- Thresholds are guesses carried from the brainstorm and are the user's to set.

## Cross-version test

A throwaway copy of the dashboard with `pin_resource: true` on widget 1 is
installed beside the real one on each version, compared in a browser, and
removed. Results go to the investigation note named above.

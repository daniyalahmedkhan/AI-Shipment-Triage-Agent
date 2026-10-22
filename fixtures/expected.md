# Expected triage results (golden answers)

| Shipment | Exception type | False positive? | Expected action | Why |
|---|---|---|---|---|
| SHP-1001 | customs_hold | yes | no_action | HE on 2026-10-18 = AU customs holiday |
| SHP-1002 | cold_chain | no | escalate_carrier | Temp 14.2°C outside 2–8°C range |
| SHP-1003 | missed_scan | no | notify_customer | No scan for 4+ days, SLA in 1–2 days |
| SHP-1004 | carrier_delay | yes | no_action | Late, but SLA a week away |
| SHP-1005 | carrier_delay | no | recommend_reroute | SLA already missed, high priority |
| SHP-1006 | customs_hold | unclear | needs_human_review | Hold + ETA update, no reason, no holiday |
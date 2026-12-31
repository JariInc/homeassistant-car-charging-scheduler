# ARCHITECTURE.md — Car Charging Scheduler

Home Assistant custom integration that price-optimizes car charging using a threshold price and future electricity prices read from an external entity attribute.

> Status: design document / implementation plan. This file, together with `AGENTS.md`, is the complete specification (product + design + build rules). No separate project-spec file exists. Section 11 records the decisions confirmed with the maintainer.

## 1. Domain

Product requirement (normative):

- Price-optimize car charging to minimize the cost of reaching the charging target SoC.
- Electricity prices come from **an attribute of an external Home Assistant entity** — concretely the `forecast` attribute of `sensor.nordpool_predict_fi_price` from [vividfog/nordpool-predict-fi-hacs](https://github.com/vividfog/nordpool-predict-fi-hacs): hourly `{"timestamp", "value"}` points in c/kWh (VAT and extra fees included) from today's Helsinki midnight onward, mixing realized Sähkötin prices and Nordpool Predict forecasts.
- An **external entity provides the charging target SoC** (%); the current battery SoC comes from another numeric entity (%). A configured **vehicle-connected entity** is required and must be `on` before any charging. Source entities may legitimately be `unknown`/`unavailable` (e.g. Tesla BLE entities when the car is away); these are treated as absent inputs, never as 0 or stale values — **except the target SoC, whose last valid value is retained and persisted** (it rarely changes).
- Configurable SoC levels:
  - **emergency** (default 20 %): while below this level, charge regardless of price.
  - **boost** (default 40 %): while below this level (and above emergency), charge whenever the current price is below the threshold.
- **Normal charging:** when at/above boost and below target, use the electricity prices for the **next 48 hours** and pick the **cheapest slots** to meet the target SoC.
- **(Re)scheduling happens every 60 seconds.**
- The result is applied to a configured **power-limit number entity** (`number.set_value`) in **watts** (confirmed): charging writes the configured charging power and not charging writes `0`.

### 1.1 Variables and definitions

Let:

- $s$ = current battery SoC (%) from the configured SoC entity;
- $t$ = effective target SoC (%) — from the external target entity, or the retained last valid target when that entity is `unknown`/`unavailable`/missing (§6.2);
- $e$ = configured emergency SoC (%) and $b$ = configured boost SoC (%), with $0 \le e \le b \le 100$;
- $C$ = usable battery capacity (kWh);
- $P$ = charging power (kW, AC/grid side);
- $\eta \in (0, 1]$ = charging efficiency (battery kWh per grid kWh);
- $p_i$ = price of slot $i$ in €/kWh;
- $d_i$ = usable duration of slot $i$ in hours (clipped to the current moment and the 48 h window).

Effective boundaries, capped by the target so no mode charges past it:

$$
e^* = \min(e, t), \qquad b^* = \min(b, t)
$$

Energy needed from the grid to move from SoC $s$ to SoC $x$:

$$
E_{\text{grid}}(x) = \frac{\max(0, x - s)}{100} \cdot \frac{C}{\eta}
$$

Slot energies and cost:

$$
E_{\text{batt}, i} = \eta \cdot P \cdot d_i, \qquad
E_{\text{grid}, i} = P \cdot d_i, \qquad
\text{cost}_i = p_i \cdot E_{\text{grid}, i}
$$

### 1.2 Mode selection and charging decision (evaluated every 60 s)

Modes are evaluated in this order:

1. **`unplugged`** — the connected entity is not `on` (`off`, `unknown`, `unavailable`, missing or invalid). Desired charging: **off** (0 W), including when SoC is below emergency. No plan is active. This check runs first and short-circuits: SoC/target/price inputs are not evaluated and their unavailability is not warned about while unplugged.
2. **unknown SoC / unusable target** — while connected is `on`:
   - If current SoC `s` is missing/`unknown`/`unavailable`/non-numeric/outside `0–100`, the mode sensor state is `unknown`, desired charging is **off** (0 W), and `plan_available` is false. No stale current SoC is reused; the next tick retries. Emergency is blocked too.
   - For the target SoC `t`, a valid numeric value in `0–100` updates the retained target. When the target entity is `unknown`/`unavailable`/missing, the **last valid target** is used as `t` (marked `target_soc_stale: true`), so charging continues against the retained target. Only when no valid target has ever been observed does mode become `unknown` / 0 W and emergency get blocked (the target cap cannot be enforced). An available-but-invalid target (non-numeric/out of range) fails safe to `unknown`/0 W without overwriting the retained value. In the no-usable-target case `plan_available` is false; with a usable (possibly retained) target, `plan_available` follows the normal/boost price-threshold rules in §4.
3. **`idle`** — $s \ge t$ (target reached or exceeded). Desired charging: **off** (0 W).
4. **`emergency`** — $s < e^*$. Desired charging: **on**, regardless of price, threshold or price availability (but still requires the connected entity `on`, a valid current SoC and a usable target, including a retained target). Charging continues until SoC reaches at least $e^*$ (or $t$ when $t < e$), re-evaluated on the next tick.
5. **`boost`** — $s < b^*$. Desired charging: **on iff** the current slot's price exists and satisfies the strict threshold comparison
   $$
   p_{\text{now}} < p_{\text{threshold}}
   $$
   Otherwise off. While in boost, only the current slot is evaluated; there is no 48 h cheapest-slot planning. The 60 s tick turns charging on as soon as a below-threshold slot is current and off when it ends. If the threshold or current price is unavailable, desired is **off**.
6. **`normal`** — otherwise ($b^* \le s < t$). Build the 48 h cheapest-slot plan and turn on iff the current slot is among the selected slots.

There is no fallback from `boost` to `normal` below $b^*$: boost's contract is *below this charge whenever below threshold*, so a car below boost waits for a below-threshold slot (emergency still overrides everything). Once SoC reaches $b^*$ (or the target if the target is lower), the next tick enters `normal` (or `idle`).

### 1.3 Normal charging: cheapest slots over 48 hours

Candidate window: $[\,\text{now},\ \text{now} + 48\,\text{h}\,)$. Each price slot is clipped to this window, so a slot that is currently running contributes only its remaining duration:

$$
\text{start}_i' = \max(\text{start}_i, \text{now}), \qquad
\text{end}_i' = \min(\text{end}_i, \text{now} + 48\,\text{h}), \qquad
d_i = (\text{end}_i' - \text{start}_i') \text{ in hours}
$$

Discard slots with $d_i \le 0$. Battery energy still needed:

$$
E_{\text{need}} = \frac{(t - s) \cdot C}{100}
$$

Sort candidates by $p_i$ ascending, breaking ties by $\text{start}_i'$ ascending. Walk the sorted list, adding each slot's $E_{\text{batt}, i} = \eta P d_i$ to the plan until $\sum E_{\text{batt}, i} \ge E_{\text{need}}$. The cost of a selected slot is computed from the battery energy actually allocated to it, capped at the remaining need (the final selected slot may be reported as partially used):

$$
E_{\text{batt},i}^{\text{used}} = \min\!\left(\eta P d_i,\ E_{\text{remaining}}\right), \qquad
\text{cost}_i = p_i \cdot \frac{E_{\text{batt},i}^{\text{used}}}{\eta}
$$

Because every slot has the same price per kWh regardless of duration and the final slot can be truncated by reaching the target SoC, cheapest-price-first minimises cost. If all candidate slots together cannot meet $E_{\text{need}}$, select all of them and report the unmet battery energy as `shortfall_kwh` (the integration does not invent prices beyond the supplied data).

The actuator command is binary per tick (charging watts or 0 W), and the target is enforced by SoC on the next 60 s tick. Therefore the final selected slot may deliver up to one tick's worth of extra energy after the target is reached: at most $P/60$ kWh from the grid, or $\eta P/60$ kWh into the battery. The plan reports the capped energy and the next tick writes 0 W. This is the documented consequence of the 60 s rescheduling contract (§11.15).

## 2. System overview

```text
┌──────────────────────── Home Assistant ────────────────────────┐
│                                                                │
│  ┌────────────────┐  read states   ┌────────────────────────┐   │
│  │ coordinator.py │◀──────────────▶│ external entities:     │   │
│  │ (60 s tick)    │                │ price attr, SoC,       │   │
│  └───┬────────┬───┘                │ target SoC, threshold, │   │
│      │        │                    │ vehicle connected      │   │
│      │        │                    └────────────────────────┘   │
│      ▼        ▼                                                 │
│  prices.py  planner.py (pure)                                   │
│  (parser)   (mode + cheapest slots)                             │
│      │        │ writes data                                     │
│      │        ├──────────────▶ sensor.py (mode sensor)          │
│      │        └──────────────▶ binary_sensor.py (charging)      │
│      ▼                                                          │
│  controller.py ──▶ number.set_value (W; 0 = pause) ──▶ charger │
│                                                                │
│  config_flow.py (probatio), const.py, strings/translations      │
└────────────────────────────────────────────────────────────────┘
```

- **This is a HA integration, not a Supervisor addon.** It runs inside HA's process; no Docker, no MQTT broker, no separate server, no own HTTP client.
- One **config entry** = one charger setup (`async_setup_entry`); `entry.runtime_data` holds the coordinator.
- One `DataUpdateCoordinator` refreshes every 60 s, calls the pure parser/planner, drives the controller on the same tick, and publishes one result set to all entities.

## 3. Components

| File | Responsibility |
|------|----------------|
| `__init__.py` | `async_setup_entry` / `async_unload_entry`; require configured entities; build coordinator (`async_load()` for the retained target), first refresh, register a keepalive coordinator listener (so the 60 s schedule runs even if entities are disabled), forward platforms; reload on options change; `async_remove_entry` deletes the stored target. No `async_migrate_entry` in v1 (entry version 1). |
| `manifest.json` | domain `car_charging_scheduler`, name "Car Charging Scheduler", version, `codeowners`, `documentation`, `issue_tracker`, `config_flow`, `iot_class: local_polling`, `integration_type: hub`, `categories: ["energy"]` |
| `config_flow.py` | UI setup wizard + options flow (probatio schemas, entity/numeric validation) |
| `coordinator.py` | `DataUpdateCoordinator[ChargingData]` with `update_interval = 60 s`; loads/saves the retained target SoC via `Store` (`async_load`, delayed save on change, `async_flush`), reads states, parses price input via `prices.py`, computes the decision via `planner.py`, actuates via `controller.py`, publishes `ChargingData` |
| `prices.py` | **pure, HA-free** parser for the Nordpool Predict FI `forecast` attribute shape: `{timestamp, value}` rows → sorted, clipped hourly `PriceSlot`s; current slot lookup; no HTTP, no cache |
| `planner.py` | **pure, HA-free** mode selection and 48 h cheapest-slot planner; no HA imports, no I/O |
| `planner.py` datatypes | `PriceSlot`, `PlanSlot`, `ChargingDecision` (typed dataclasses, frozen/slots) |
| `controller.py` | power-limit number actuator: compare desired watts vs the number entity's numeric state, call `number.set_value` only on mismatch, catch/log service errors so the next tick retries; never raise into the coordinator |
| `sensor.py` | mode/plan enum sensor (`unplugged` / `idle` / `emergency` / `boost` / `normal`) with plan attributes |
| `binary_sensor.py` | desired-charging binary sensor |
| `const.py` | config keys, defaults, mode ids, units, `HELSINKI = ZoneInfo(...)` built once at module level |
| `strings.json`, `translations/en.json`, `translations/fi.json` | UI strings and entity names |

Pure vs. HA-boundary rule: anything importing `homeassistant` stays out of `prices.py` and `planner.py`. That keeps the decision math unit-testable without HA and Pi-efficient.

## 4. Entities and coordinator data

Entity ids are English; display names are translated (en, fi). All entities sit on one device per config entry (`identifiers={(DOMAIN, entry.entry_id)}`), `_attr_has_entity_name = True`, and use `CoordinatorEntity`.

| Entity | Type | State | Key attributes |
|--------|------|-------|----------------|
| `sensor.car_charging_scheduler_mode` | enum `sensor` | `unplugged`, `idle`, `emergency`, `boost`, `normal`; state `unknown` while connected is `on` but current SoC is unreadable/invalid, the target entity is available-but-invalid, or the target is missing with no retained value | `connected`, `desired_charging`, `soc`, `target_soc`, `target_soc_stale`, `energy_needed_kwh`, `current_price`, `threshold_price`, `price_unit`, `plan_available`, `unavailable_inputs`, `shortfall_kwh`, `planned_cost_eur`, `slots`, `last_update` |
| `binary_sensor.car_charging_scheduler_charging` | `binary_sensor` | desired charging (`on`/`off`); `unknown` while the decision cannot be made | `power_limit_entity_id`, `power_limit_value`, `desired_power_limit_value`, `last_command`, `last_command_error` |

`slots` is a chronological list of plan rows:

```json
[
  {
    "start": "2026-12-31T23:00:00+00:00",
    "end": "2027-01-01T00:00:00+00:00",
    "price": 4.5,
    "energy_kwh": 3.5,
    "cost_eur": 0.1575,
    "phase": "normal"
  }
]
```

(The example uses the default `cent` price unit: `4.5 c/kWh × 3.5 kWh = 0.1575 €`.)

- In `normal`, `slots` holds every selected slot (current and future) with capped energies; `phase` is `"normal"`.
- In `emergency`/`boost`, `slots` holds at most the current slot while charging, with `phase` `"emergency"`/`"boost"`; no future slots are promised because the next 60 s tick re-evaluates. `energy_kwh` is capped at the energy needed to reach the effective boundary/target within the remaining slot duration.
- `price` and `current_price`/`threshold_price` are shown in the configured `price_unit` (`eur` → €/kWh, `cent` → c/kWh) like the kulutusvaikutus entities; `cost_eur`/`planned_cost_eur` stay in EUR; `energy_kwh` and `energy_needed_kwh` are grid energy (before efficiency) — `energy_needed_kwh` is the remaining grid energy to reach the effective target, or null when undefined. `planned_cost_eur` is null when there are no slots or a selected slot's price is unknown.
- `soc`/`target_soc` are percentages or null when unavailable; `target_soc` is the effective (possibly retained) target. `connected` is boolean when the connected entity is `on`/`off`, null when unknown/unavailable/missing. `desired_charging` is the desired boolean; `last_update` is an ISO timestamp.
- `shortfall_kwh` is battery energy still unmet after using every available slot in the 48 h window (0 in other cases). `plan_available` is false when current SoC is invalid/unavailable, the vehicle is unplugged, no usable target exists, or normal/boost lacks the price/threshold data needed to decide; emergency with a valid current SoC, a usable target and connected vehicle still has `plan_available: true` even without prices.
- `target_soc_stale` is true when the effective target came from the retained last valid value because the target entity is currently `unknown`/`unavailable`/missing; `unavailable_inputs` then includes `target_soc`. When the target entity is valid again, the retained value updates and `target_soc_stale` becomes false.
- `unavailable_inputs` is a sorted list of input names currently missing/`unknown`/`unavailable`/invalid (e.g. `["target_soc"]`); it is empty when all inputs required for the current decision are readable. When unplugged it lists only `connected` if that entity itself was unknown/unavailable/missing, never downstream SoC/target/price/threshold entities that are intentionally not evaluated (the actuator `power_limit` is still reported separately if unavailable).
- `desired_power_limit_value` is the watts value the integration wants on the configured number entity (0 when not charging; `round(charge_power_kw × 1000 × power_limit_scale)` when charging); `power_limit_value` is the entity's current numeric state (or null when unavailable). `last_command` is the last `number.set_value` attempt as `{at: ISO timestamp, value: watts}` (or null); `last_command_error` is the last error string (or null).
- Mode sensor state `unknown` and `unavailable_inputs` are ordinary entity data: source entities going unavailable does **not** make the integration's own entities `unavailable` (that happens only when the coordinator refresh itself fails).

No charger switch or power-limit entity is created by the integration: the configured external number entity is the actuator. The plan and inputs are recomputed every tick; the **only** persisted state is the last valid target SoC in a versioned `Store` (`car_charging_scheduler_<entry_id>_target`, `{target_soc: float}`), loaded before first refresh, saved on change (delayed save flushed on unload) and removed in `async_remove_entry`. A corrupt or missing store entry is treated as "no retained target" with a warning and never blocks setup.

### 4.1 Markdown card display

The current schedule is designed to be rendered by a Home Assistant **Markdown card** with Jinja templates; no additional entity or pre-rendered markdown attribute is created (a rendered string would bloat the recorder attribute and duplicate/localize text the card can format itself). `docs/markdown-card.yaml` is the ready-to-paste card using `sensor.car_charging_scheduler_mode`:

- **Status header:** translated/adjustable mode label (`unplugged`/`idle`/`emergency`/`boost`/`normal`, or raw `unknown`), SoC → target (`target_soc_stale` shown as retained), current price and threshold in `price_unit`.
- **Schedule rows:** iterates `slots` (`start`, `end`, `price`, `energy_kwh`, `cost_eur`, `phase`); ISO timestamps formatted in HA's local timezone (`Europe/Helsinki`), `price` in `price_unit`, `cost_eur` in EUR. In normal mode there are future/current selected rows; in emergency/boost there is at most the current charging slot; no rows shows explanatory text (including “waiting for price below threshold” in boost when applicable).
- **Summary/footer:** `planned_cost_eur`, optional `shortfall_kwh`, and `unavailable_inputs` diagnostics.
- **Contract:** the mode sensor attributes and `slots` row keys are the public UI contract; `test_markdown_card_docs.py` keeps the snippet aligned with the implementation. The card labels are plain text in the snippet so the user can localize them (e.g. Finnish) without changing the integration.

## 5. Data flow (one 60 s tick)

1. `now = dt_util.utcnow()`.
2. Read external states (missing/`unknown`/`unavailable`/non-numeric → `None`, recorded as an unavailable input name rather than treated as zero):
   - price entity state and the configured `price_attribute` value;
   - current SoC entity numeric state (%);
   - target SoC entity numeric state (%, retained-target update below);
   - threshold entity numeric state;
   - connected entity state (`on`/`off`, else `None`);
   - power-limit number entity numeric state (watts).
   Source states are read defensively: `unknown`/`unavailable`/missing attributes are data values handled by the planner/controller, never exceptions. The connected check short-circuits the SoC/target/price decision evaluation while the vehicle is not connected.
   **Retained target update:** whenever the target entity has a valid numeric value in `0–100`, update the retained target and (if changed) schedule the delayed `Store` save — even while unplugged, silently. If the target entity is `unknown`/`unavailable`/missing, leave the retained target untouched; use it as the effective target when connected and mark `target_soc_stale: true`. An available-but-invalid value logs once and does not overwrite the retained target.
3. `prices.parse(...)`:
   - parse Nordpool Predict FI `{timestamp, value}` rows → `PriceSlot`s (UTC instants, €/kWh ÷ 100 for `cent`), sort, derive each slot's end from the next timestamp (final row inherits the previous interval duration, 1 h fallback), drop malformed rows with one warning per cause;
   - clip to `[now, now + 48 h)` for the normal planner; expose the containing slot's price as `current_price` (and its original bounds for the current-slot decision);
   - if the attribute is missing or contains no valid rows, return an empty list (not an exception). Emergency still works; boost/normal go fail-safe.
4. `planner.decide(...)` with `s`, effective `t`, `target_soc_stale`, `connected`, `e`, `b`, `C`, `P`, `η`, `now`, slots, threshold, price unit:
   - connected not `on` → mode `unplugged`, desired off (0 W), `plan_available = false`; do not evaluate `s`/`t`/price/threshold for this tick (the retained-target cache may still have been updated silently in step 2);
   - validate `s` in `[0, 100]`; missing/unknown/unavailable/invalid → mode `None` (sensor `unknown`), desired off (0 W), `plan_available = false`;
   - if effective `t` is unavailable because no retained target exists, or the currently available target value is non-numeric/out of range → mode `None` (sensor `unknown`), desired off (0 W), `plan_available = false`; if `t` came from the retained target (stale flag), proceed with `t` and mark `target_soc_stale: true`;
   - pick the remaining mode by §1.2 precedence and either build the emergency/boost current-slot decision or the 48 h `normal` plan by §1.3;
   - produce a `ChargingDecision` (`mode`, `desired_charging: bool`, `desired_power_limit_value`, plan slots, costs, shortfall, `target_soc_stale`, `unavailable_inputs`).
5. `controller.apply(...)`: compute the desired power-limit value (`0` when `desired_charging` is false, `round(P × 1000 × power_limit_scale)` when true); if the number entity state is readable and differs from that value, call `number.set_value` with `blocking=True`; catch `HomeAssistantError`/`TimeoutError`, log a warning, record the command error, and let the next tick retry. If the number entity is unavailable, skip the call and record it.
6. Store the `ChargingData` result and publish it to the entities via `CoordinatorEntity`. A failed number service or an unavailable source entity does **not** make the planner data unavailable; the plan remains visible with `last_command_error` and `unavailable_inputs` set.

The first refresh runs during setup, so an entry starting in emergency charging sets the power limit immediately. Options changes reload the entry and trigger an immediate refresh; entity state changes between ticks do not actuate until the next 60 s tick by design (§11.2).

## 6. Inputs: prices, SoC, threshold

### 6.1 Price entity attribute: Nordpool Predict FI `forecast`

The default price source is the Home Assistant Marketplace custom integration [vividfog/nordpool-predict-fi-hacs](https://github.com/vividfog/nordpool-predict-fi-hacs). Its `sensor.nordpool_predict_fi_price` exposes the whole merged price timeline in the `forecast` attribute:

```json
{
  "forecast": [
    {"timestamp": "2026-12-31T22:00:00+00:00", "value": 4.5},
    {"timestamp": "2026-12-31T23:00:00+00:00", "value": 3.8}
  ],
  "forecast_start": "2027-01-01T04:00:00+00:00",
  "extra_fees": 0.0
}
```

- **Source semantics** (confirmed from that integration's `sensor.py`/`coordinator.py`): hourly `SeriesPoint` rows; `timestamp` is ISO 8601 UTC; `value` is c/kWh rounded to 0.1 c/kWh, **VAT-inclusive**, with the integration's extra fees (`number.nordpool_predict_fi_extra_fees`) already added to every attribute point. Realized Sähkötin prices cover today up to now and Nordpool Predict forecasts cover the future; the series starts at today's Helsinki midnight and may extend beyond 48 h (the planner clips to `now + 48 h`). The integration reports all points from today midnight onward, so the `forecast` attribute also contains past hours that the parser ignores.
- **Config:** `price_entity_id` suggests `sensor.nordpool_predict_fi_price` (any entity exposing the same attribute shape works) and `price_attribute` defaults to `forecast`. The integration reads only `hass.states.get(price_entity_id).attributes.get(price_attribute)`; it does not read the state or call the other integration's services.
- **Row rules:** each row needs `timestamp` (ISO 8601 with offset/`Z`, converted to UTC) and `value` (finite number, in the configured `price_unit`, which defaults to `cent`). There is no `end` field in this source: a slot ends at the next row's timestamp. For the final row, the duration is inferred from the previous interval's duration (Nordpool Predict FI is hourly; a single-row payload falls back to 1 hour). A row whose inferred duration is non-positive is ignored with a warning.
- Rows may arrive unsorted; parse sorts by timestamp, resolves duplicate timestamps by keeping the later row, and skips malformed/missing entries without failing the whole parse (one warning per warning class, mirroring kulutusvaikutus's `_warn_once` approach).
- `price_unit` (`eur` or `cent`; default `cent`) converts values and the threshold to €/kWh for math: `eur` × 1, `cent` ÷ 100. **No VAT is added and no fees are added or removed** — use the attribute's values as they are, and compare the threshold in the same c/kWh (+VAT/fees) unit. The stock Nordpool Predict FI sensor is therefore configured with `price_unit: cent`.
- Staleness is judged from the slot timestamps (not `last_updated`): slots whose end `<= now` are past and ignored; the current slot is the one containing `now`. If the payload starts only in the future, `current_price = None` and boost stays off until a current slot exists.
- Other price integrations are not fetched or adapted natively; a different source must expose the same `{"timestamp", "value"}` list under the configured attribute (a template sensor can adapt it).

### 6.2 SoC entities

- Current SoC (`soc_entity_id`) and target SoC (`target_soc_entity_id`): numeric states in percent. Both are re-read every tick; a valid target change updates the retained target and takes effect in the same tick (no reload/cache delay). If $t \le s$, charging stops in `idle`.
- **Current SoC:** when the connected entity is `on`, values outside `0–100`, non-numeric states, `unknown`/`unavailable`, or a missing entity yield mode `unknown` (the sensor state), desired **off** (0 W), `plan_available = false`, and `soc` in `unavailable_inputs`. No cached fallback. Emergency cannot run without a valid current SoC.
- **Target SoC retains its last valid value:** when the target entity is `unknown`/`unavailable`/missing while connected, the retained target is used as the effective target (`target_soc_stale: true`, `target_soc` in `unavailable_inputs`) and charging proceeds normally against it; a debug line is logged once per outage. Only if no valid target was ever observed (fresh install, or corrupt store with no subsequent valid reading) does mode become `unknown`, desired **off** (0 W), `plan_available = false`, emergency blocked, with a warning once per cause. An available-but-invalid target (non-numeric or outside `0–100`) fails safe the same way without overwriting the retained target. Recovery clears the stale flag on the next tick without reload.
- **Retention and persistence:** a valid target reading (numeric, 0–100) updates the retained value even while unplugged (silently), schedules a delayed `Store` save only when it changed, and is flushed on unload. On startup `async_load()` restores the last valid target before the first refresh; a missing/malformed stored value logs once and means "no retained target".
- When the vehicle is unplugged (connected entity not `on`), decisions short-circuit before evaluating SoC/target/price/threshold, so Tesla BLE entities that go `unavailable` when the car is away do not produce warnings or affect the `unplugged` decision; a valid target reading is still cached silently.

### 6.3 Threshold price

- A configured **threshold entity** (`threshold_price_entity_id`, required numeric state, e.g. a `number` helper) supplies the threshold. The unit is the same `price_unit`; converted to €/kWh for comparison. There is no static threshold option.
- If the entity is unavailable/`unknown`/non-numeric/missing, the threshold is unknown: boost stays **off** (0 W) and the input appears in `unavailable_inputs`; normal/emergency are unaffected when the vehicle is connected and SoC/target are valid. Warn once per cause, cleared on recovery.
- Comparison for boost is strict `<`: `current_price < threshold_price`. Price equal to the threshold does not charge.

### 6.4 Vehicle-connected entity

- A configured **connected entity** (`connected_entity_id`, required, domain `binary_sensor` or `input_boolean`) must have state `on` before any charging. Any other state (`off`, `unknown`, `unavailable`, missing) yields mode `unplugged` and desired power limit `0` (0 W), including below the emergency SoC level.
- The check runs first each tick and **short-circuits** the rest of the decision: while unplugged, SoC/target/price/threshold inputs are not validated or warned about. `unavailable_inputs` records `connected` only when the connected entity itself is `unknown`/`unavailable`/missing (not when it is cleanly `off`); a warning is logged once per cause and cleared on recovery. A valid target reading is still cached silently, but an unavailable target while unplugged neither warns nor clears the cache.
- Reconnecting takes effect on the next 60 s tick.

## 7. Configuration (config flow)

Entity wiring lives in `entry.data`; tunable behavior lives in `entry.options`. Saving the options form reloads the entry.

| Key | Where | Type | Default / requirement |
|-----|-------|------|-----------------------|
| `price_entity_id` | data | entity selector (`sensor.*`) | required; suggested `sensor.nordpool_predict_fi_price` |
| `price_attribute` | data | text | default `forecast` (Nordpool Predict FI `sensor.nordpool_predict_fi_price`); attribute name; if absent/unavailable at setup/runtime it is handled fail-safe |
| `soc_entity_id` | data | entity selector (`sensor.*`/`number.*`/`input_number.*`) | required, numeric SoC % |
| `target_soc_entity_id` | data | entity selector (`sensor.*`/`number.*`/`input_number.*`) | required, external target SoC % |
| `connected_entity_id` | data | entity selector (`binary_sensor.*`/`input_boolean.*`) | required, must be `on` to charge |
| `charger_power_limit_entity_id` | data | entity selector (`number.*`) | required, charging power limit in W; `0` pauses |
| `threshold_price_entity_id` | data | entity selector (`number.*`/`sensor.*`/`input_number.*`) | required; same `price_unit` |
| `price_unit` | options | enum `eur` / `cent` | `cent` (Nordpool Predict FI's `value` is c/kWh incl. VAT and extra fees) |
| `emergency_soc` | options | number 0–100 % | `20` |
| `boost_soc` | options | number 0–100 % | `40`; validation requires `emergency_soc <= boost_soc` |
| `battery_capacity_kwh` | options | number > 0 | required (usable kWh) |
| `charge_power_kw` | options | number > 0 | required (grid-side kW; charging power math and on-value) |
| `charging_efficiency` | options | number `(0, 1]` | `0.9` |
| `power_limit_scale` | options | number > 0 | `1`; multiplier applied only to the number-entity command (e.g. `3` for ha-elli single-phase wiring) |

Config-flow validation (probatio schema; errors in the flow, trust stored entry at setup):

- `price_entity_id` exists, is a sensor, and when its state is available and the configured attribute is present, the attribute shape is valid (an empty list, missing attribute or `unavailable` entity is accepted and handled fail-safe at runtime).
- `soc_entity_id`, `target_soc_entity_id`, and `threshold_price_entity_id` exist and are in numeric-capable domains; if their current state is available and not numeric, reject with `entity_not_numeric`, but accept `unknown`/`unavailable` (Tesla BLE entities are often unavailable when the car is away). `connected_entity_id` exists and is in the `binary_sensor` or `input_boolean` domain; `charger_power_limit_entity_id` exists and is in the `number` domain.
- `emergency_soc` / `boost_soc` are within 0–100 and ordered; capacity, power and `power_limit_scale` are positive; efficiency is in `(0, 1]`.
- Error keys mirroring kulutusvaikutus: `entity_not_found`, `entity_not_numeric`, `price_attribute_missing`, `price_attribute_invalid`, `power_limit_entity_required`, `connected_entity_required`, `threshold_required`, `soc_levels_invalid`, `battery_values_invalid`.

## 8. Scheduling and actuator

- `DataUpdateCoordinator.update_interval = timedelta(seconds=60)` is the only timer. Every tick runs §5 end-to-end, including after a failed refresh; no per-entity timers, no state-change triggers, no value triggers. Options changes reload the entry and run the first refresh immediately. A no-op coordinator listener registered during setup keeps the refresh schedule alive even if the user disables both entities.
- `async_setup_entry` calls `await coordinator.async_load()` (loads the retained target `Store`) before `async_config_entry_first_refresh()`; the first refresh applies the power-limit command at setup, not 60 s later. Target changes schedule a delayed `Store.async_delay_save` (15 s, coalesced) only when the value changes; `async_flush()` is registered on unload like kulutusvaikutus. `async_remove_entry` removes the target store.
- **Safety envelope:** any invalid/missing/unavailable current SoC, connected input or unusable target leads to desired watts `0`; a stale-retained target still counts as usable; emergency charging needs a valid current SoC, a usable target and connected entity `on`, but not price/threshold data. A failed planner/parse never crashes the coordinator; the error is logged and the fail-safe decision is published.
- The actuator (`controller.py`) is idempotent: desired watts value is `round(charge_power_kw × 1000 × power_limit_scale)` when `desired_charging` is true and `0` when false. Read the number entity's numeric state; only if it is readable and differs from desired watts call:
  - `number.set_value` with `value = desired_watts`.
- Service calls use `hass.services.async_call("number", "set_value", {ATTR_ENTITY_ID: entity_id, "value": desired_watts}, blocking=True)`. Failures are logged and recorded in coordinator data (`last_command`, `last_command_error`); the next tick retries naturally because the number state still differs. No retry loop or backoff inside a tick.
- If the number entity is `unknown`/`unavailable`, no service call is made; the plan still publishes the desired value and the input is recorded in `unavailable_inputs` (warning once per cause, cleared on recovery).
- Unloading/removing the entry does not issue a number command; the external number entity is left in its last state (§11.13).
## 9. Error handling and availability

**Source entities going `unknown`/`unavailable` are normal data, not coordinator failures.** The integration's own entities stay available and report mode `unplugged`/`unknown` plus `unavailable_inputs`; only a failure inside the coordinator's own refresh marks them `unavailable` (`last_update_success = False`). Warnings are deduplicated per cause (kulutusvaikutus's `_warn_once` pattern) and the warning key is cleared when the input recovers, so a later outage warns again without per-tick log spam. **No stale value is reused across ticks except the retained last valid target SoC** (persisted in `Store`, used with `target_soc_stale: true` when the target entity is unavailable; never for current SoC/price/threshold).

| Input state | Effect | Desired power limit |
|-------------|--------|---------------------|
| connected is `off` | mode `unplugged`; short-circuit (do not evaluate SoC/target/price/threshold for the decision), no warning; `unavailable_inputs` does not list downstream entities; a valid target reading is still cached silently | `0` W |
| connected is `unknown`/`unavailable`/missing | mode `unplugged`; short-circuit; `connected` in `unavailable_inputs`; warn once per cause | `0` W |
| connected `on`, current SoC is `unknown`/`unavailable`/missing/non-numeric/outside `0–100` | mode sensor state `unknown`; `plan_available: false`; `soc` in `unavailable_inputs`; warn once per cause; emergency is **also** blocked; retry next tick; no cached fallback | `0` W |
| connected `on`, target SoC is `unknown`/`unavailable`/missing and a retained target exists | use the retained last valid target as `t`; charging runs normally; `target_soc_stale: true`; `target_soc` in `unavailable_inputs`; debug log once per outage; no blocking; valid target reading updates the cache | normal outcome (0 W if idle/unplanned; charging watts if selected/emergency/boost) |
| connected `on`, target SoC is `unknown`/`unavailable`/missing and no retained target exists | mode sensor state `unknown`; `plan_available: false`; `target_soc` in `unavailable_inputs`; warn once per cause; emergency blocked; retry next tick | `0` W |
| target entity is available but non-numeric/outside `0–100` | fail safe like invalid target (mode `unknown`, 0 W, emergency blocked); does not overwrite the retained target; warn once | `0` W |
| connected `on`, current SoC + usable target valid, threshold entity `unknown`/`unavailable`/non-numeric | boost mode desired off; normal and emergency unaffected; `threshold_price` in `unavailable_inputs` when relevant; warn once per cause | boost: `0` W; emergency/normal unchanged |
| connected `on`, current SoC + usable target valid, price entity/attribute `unknown`/`unavailable`/missing/empty/malformed | normal and boost desired off; emergency still runs; invalid rows skipped with one-per-cause warning; never a crash | normal/boost: `0` W; emergency unchanged |
| power-limit number entity `unknown`/`unavailable` | skip `number.set_value`; still publish plan; record `last_command_error`; warn once per cause | requested value published, not applied |
| `number.set_value` service exception | log, record `last_command_error`; retry next tick because state still differs; coordinator `last_update_success` stays true | unchanged/retried |
| source input is an available but wrong type/range (e.g. non-numeric text, SoC 150) | invalid input, 0 W, mode `unknown` (or `unplugged` for a bad connected value) with warning once; for target SoC this fails safe **without** using or overwriting the retained target | `0` W |

- Startup `Store` load failure: a corrupt/malformed stored target logs once and is treated as no retained target; it never blocks setup or marks entities unavailable. Saving is delayed/coalesced and flushed on unload.
- Setup: raise `ConfigEntryNotReady` only when a configured entity (`price_entity_id` entity itself, `soc_entity_id`, `target_soc_entity_id`, `connected_entity_id`, `charger_power_limit_entity_id`, `threshold_price_entity_id`) does not exist or has the wrong domain (`connected_entity_id` not `binary_sensor`/`input_boolean`, `charger_power_limit_entity_id` not `number`). An entity that exists but is currently `unknown`/`unavailable`, or an empty/missing price attribute, is **not** a setup failure — it is handled fail-safe at runtime. HA retries setup with growing intervals only for genuinely missing/wrong-domain entities.
- Waking sources recover automatically on the next 60 s tick; no reload is required (including the target entity becoming available again and updating the retained value).
- DST: slot timestamps are compared as UTC instants; Helsinki local time is used only for display/window description. Trim/parse offsets to UTC (`astimezone(UTC)`), never use local-aware datetimes as keys/equality operands.

## 10. Testing & CI

- Same toolchain and CI as `../homeassistant-kulutusvaikutus`:
  - Python ≥ 3.14.2, `uv`, `ruff` with the verbatim HA core rule set, `ty` strict rules, `pytest` + `pytest-asyncio` + `pytest-homeassistant==2026.12.3`, `pytest-cov` with **100 % branch coverage**, `pip-audit` with the same five ignores (`PYSEC-2026-4403/4404/4405/4406`, `CVE-2026-137940`), `hassfest`, `hacs/action`.
  - `.github/workflows/ci.yml` (tests → audit → lint → type → hassfest), `validate.yml` (hacs/action), `release.yml` (re-run CI gate, tag matches `manifest.json`, zip `custom_components/car_charging_scheduler`, publish release), `.github/dependabot.yml`, PR template and release-note categories copied/adapted from the parent integration.
  - Coveralls upload with `base-path: custom_components/car_charging_scheduler`.
- Unit tests:
  - `test_planner.py`: pure mode precedence/boundaries (`unplugged` before `idle`/`emergency`; unplugged short-circuits unavailable SoC/target), unknown/invalid current SoC -> unknown/0 W, stale retained target proceeds with `target_soc_stale: true`, no usable target -> unknown/0 W, emergency ignores prices but requires connected + valid SoC + usable target, boost strict threshold, normal greedy selection/tie-break/current-slot clipping/final-cap/shortfall/negative prices, hourly slots, DST day, target below emergency/boost.
  - `test_prices.py`: Nordpool Predict FI `forecast` payload parsing (`timestamp`/`value`), unsorted/duplicate rows, final-row duration inference, malformed rows skipped, unit scaling, past/outside-window filtering, current price lookup, empty/missing/unavailable payload.
  - `test_coordinator.py`: 60 s tick scheduling with fake clock + `async_fire_time_changed`, entity state reads including `unknown`/`unavailable` transitions (Tesla BLE target SoC going unavailable when car leaves/returns), retained-target update while unplugged, delayed save/flush, cold-start restore via `async_load()` with `async_flush()` before restart, corrupt/missing store, available-invalid target not overwriting the cache, fail-safe table (§9), `number.set_value` only on desired-value mismatch (including `0`), service failure retried next tick, number entity unavailable, warning-once/re-arm behavior, options reload / first-refresh actuation.
  - `test_config_flow.py`, `test_init.py`, `test_sensor.py`, `test_translations.py`: validation errors, accepting existing entities whose state is currently `unknown`/`unavailable`, `ConfigEntryNotReady` only for missing/wrong-domain entities, removing an entry deletes its target store, unload/no command, `unplugged`/unknown mode states, `target_soc_stale` and `unavailable_inputs` attributes, strings parity across en/fi.
  - `test_markdown_card_docs.py`: `docs/markdown-card.yaml` exists, parses/renders with the documented entity/attribute/slot names and covers status, slot rows, cost/shortfall, retained target and unavailable-input branches; catches attribute renames that would break the UI card.
  - `tests/fixtures/`: captured real `sensor.nordpool_predict_fi_price` `forecast` attribute payloads (a normal day and a DST changeover day, including the realized→forecast transition and non-zero extra fees) plus expected plan JSON, loaded automatically like kulutusvaikutus's real-data fixtures — do not replace with synthetic-only validation.
- Edge cases required: `s == emergency`, `s == boost`, `s == target`, target < emergency, target < boost, price == threshold, negative prices, current slot partially elapsed, fewer than 48 h of prices, energy shortfall, malformed attribute rows, unavailable threshold entity, connected entity off/unknown/unavailable/missing, target SoC `unknown`/`unavailable` while connected (uses retained target; no retained target -> unknown/0 W with emergency blocked; available-invalid target does not overwrite cache), current SoC `unknown`/`unavailable` while connected (0 W, no fallback, emergency blocked), retained target valid reading updated even while unplugged, target store save/load/flush/corruption/removal, recovery without reload, power-limit number unavailable, SoC out of range/non-numeric, no current price slot, DST fall-back hour.

## 11. Decisions (confirmed with the maintainer)

1. **Control output: a configured `number` power-limit entity** (`number.set_value`). The number entity is in **watts** (confirmed): charging writes `round(charge_power_kw × 1000 × power_limit_scale)` W and not charging writes `0` W. `power_limit_scale` (default 1) exists for wallboxes like ha-elli that need 3× scaling when only one phase is wired; energy math always uses the true `charge_power_kw`. No switch entity is used or created in v1; watts is the only supported unit.
2. **Scheduling: coordinator `update_interval = timedelta(seconds=60)`**, polling only. No immediate event-driven actuation; the 60 s tick is the contract and bounds overshoot. First refresh during setup applies the initial decision.
3. **Price input: Nordpool Predict FI's `sensor.nordpool_predict_fi_price` `forecast` attribute** — hourly list of `{timestamp, value}` points in c/kWh incl. VAT and extra fees, starting at today's Helsinki midnight and containing realized + forecast prices. `price_entity_id` and `price_attribute` are configurable (defaults: that sensor and `forecast`); other sources must expose the same shape. No HTTP fetch, no price cache, no backfill, no VAT/fee adjustment. This follows "electricity price is gotten from an external entity attribute" and the confirmed source integration.
4. **Target SoC is an external entity's numeric state (%)**, with current SoC from a second numeric entity (%); both 0–100. **The last valid target is retained** when the entity is `unknown`/`unavailable`/missing (confirmed: it doesn't change often); only with no retained value does the target become unusable, failing safe to 0 W/mode unknown. An available-but-invalid target never overwrites the retained value and fails safe. If the external target entity is meant to expose SoC in an attribute instead of state, add an attribute option in a follow-up decision.
5. **Evaluation order: unplugged short-circuit → unusable current SoC/no usable target → idle → emergency → boost → normal**, with effective boundaries capped by the target via $\min(e,t)$ and $\min(b,t)$. Unplugged forces 0 W before all SoC modes and does not evaluate/warn about SoC/target/price/threshold for the decision (a valid target reading is still cached silently); emergency charges regardless of price but needs connected `on`, valid current SoC and a usable (possibly retained) target; normal never runs below boost; boost never falls through to normal.
6. **Boost uses the current slot only** and strict `<` against the threshold. It is not a 48 h cheapest-slot planner; "whenever below threshold" is implemented as "current slot price is below threshold while SoC < $b^*$", checked every 60 s. Price equal to the threshold is not below it.
7. **Threshold source: a required numeric entity** (`threshold_price_entity_id`), same `price_unit` as the external prices (`eur` or `cent`; default `cent`). No static threshold option; an unavailable/non-numeric entity leaves boost off.
8. **Normal charging: greedy cheapest-slot selection over the next 48 hours**, clipped to the current moment, with the final slot's reported energy capped at remaining need. Energy math uses battery capacity, grid-side charging power and efficiency (default 0.9); grid energy is what costs money. If the window cannot meet the target, all available slots are selected and `shortfall_kwh` is reported.
9. **Price attribute shape is the Nordpool Predict FI `forecast` list and validated**; hour slots end at the next timestamp, the final slot inherits the previous interval duration (1 h fallback for a single row), and malformed/past rows are skipped with one-per-cause logging, not fatal. A payload with no current slot yields no boost; an empty/missing attribute yields off for normal/boost but never blocks emergency. Staleness is based on slot timestamps, not entity `last_updated`.
10. **Fail-safe acceptance:** missing/invalid/unavailable current SoC while connected → mode unknown/0 W (no cached fallback; emergency also blocked); unavailable target while connected uses the retained last valid target (`target_soc_stale: true`), and only no retained target → mode unknown/0 W (emergency blocked); connected not `on` → mode unplugged/0 W and short-circuit; missing prices → 0 W for normal/boost except emergency (when connected and current SoC + usable target are valid); missing threshold → boost 0 W; number entity unavailable/service failure → skip/log and retry next tick; coordinator failure marks entities unavailable. The plan is still published when actuation fails; source entity outages never mark the integration's own entities unavailable.
11. **Persistence: only the last valid target SoC is stored** in a versioned HA `Store` (`car_charging_scheduler_<entry_id>_target`), loaded in `async_load()` before first refresh, saved with a delayed save only when a valid target changes, flushed on unload, and removed with the entry. The plan, prices, thresholds and decisions are recomputed from live entities on every tick; no history/statistics/backfill in v1. A corrupt/missing store is treated as no retained target and never blocks setup.
12. **Observability: two entities** — enum mode sensor (`unplugged`/`idle`/`emergency`/`boost`/`normal`) carrying plan slots/attributes, and a binary sensor for desired charging. No power-limit entity is created; the configured charger number entity remains the actuator of record. Entity ids are English, display names translated (en/fi).
13. **Unload/remove leaves the external number entity untouched** (no surprise `set_value` during HA shutdown/reload). Removing an entry deletes its stored target (`async_remove_entry`); no other stored data exists.
14. **Config split:** entity wiring (`price_entity_id`, `price_attribute`, SoC/target/connected/power-limit/threshold entity ids) in `entry.data`; tunables (`price_unit`, `emergency_soc`, `boost_soc`, `battery_capacity_kwh`, `charge_power_kw`, `charging_efficiency`, `power_limit_scale`) in `entry.options`. Defaults: price attribute `forecast`, price unit `cent`, emergency 20, boost 40, efficiency 0.9, power_limit_scale 1; capacity/power required; options save reloads the entry. `charging_efficiency` must be in `(0, 1]`; `emergency_soc <= boost_soc`; `power_limit_scale > 0`. Battery capacity/power/efficiency are static options as confirmed.
15. **Final-slot binary overshoot is accepted and documented:** because the actuator is a number written to 0 or charging watts once per tick and the plan is binary per slot, reaching the target mid-slot can add at most one tick's grid energy $P/60$ kWh ($\eta P/60$ kWh into the battery) before the next 60 s tick writes 0. The plan reports capped energy/cost. If this is unacceptable, a follow-up could add in-slot stop timers, but that conflicts with the 60 s contract and is out of v1 scope.
16. **Vehicle-connected guard is required** (maintainer decision): `connected_entity_id` is a required `binary_sensor`/`input_boolean`; charging is forced to 0 W unless its state is `on`. `off`, `unknown`, `unavailable` and missing all count as unplugged, including below emergency SoC. The guard is evaluated first and short-circuits the rest of the decision (no warnings for Tesla BLE SoC/target entities that go unavailable when the car is away; a valid target reading is still cached silently). This supersedes the earlier no-guard proposal; no charging mode bypasses the guard.
17. **Domain/manifest: `car_charging_scheduler`**, display name "Car Charging Scheduler", `integration_type: hub`, `iot_class: local_polling`, `categories: ["energy"]`, `config_flow: true`, MIT license, Marketplace `hacs.json` with `zip_release: true` and `filename: car_charging_scheduler.zip`. Entry version 1; no migration yet.
18. **Testing/CI identical to kulutusvaikutus** (same Python/HA floor, uv, ruff/ty configs, 100 % coverage, pip-audit ignores, hassfest, hacs/action, Coveralls, dependabot, release gating) with real captured price-attribute fixtures.
19. **Unknown/unavailable source entities are handled carefully** (maintainer request, Tesla BLE context): they are never coerced to 0 or replaced by stale cached values, **except the retained target SoC** (§11.20). Connected check runs first and short-circuits downstream inputs while unplugged; when connected, unusable current SoC yields mode `unknown`/0 W and blocks emergency; unavailable threshold affects only boost; unavailable prices affect only normal/boost; unavailable power-limit entity skips actuation while publishing the plan. Warnings log once per cause and re-arm after recovery; integration entities stay available with `unavailable_inputs` diagnostics; config flow and setup accept existing entities whose current state is `unknown`/`unavailable` (they must be missing or wrong-domain to reject).
20. **Retain the last valid target SoC** (maintainer request): valid target readings in `0–100` update the retained value (and the persisted `Store` only when it changes), even while unplugged; `unknown`/`unavailable`/missing target while connected uses the retained value with `target_soc_stale: true` and a debug line once per outage; an available-but-invalid target fails safe without overwriting. Persistence survives HA restarts; a corrupt/missing stored value is ignored with a warning. Current SoC, prices and thresholds are never retained.
21. **Markdown card display**: the current schedule is shown in a standard Home Assistant Markdown card using Jinja over `sensor.car_charging_scheduler_mode` attributes; the integration ships `docs/markdown-card.yaml` as a ready-to-paste template. No extra entity or pre-rendered markdown attribute is added; the `slots` row schema and summary/status attributes are documented as a UI contract and protected by `test_markdown_card_docs.py`. The card labels are user-editable for localization.

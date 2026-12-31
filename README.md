# Car Charging Scheduler

Home Assistant custom integration that schedules electric-vehicle charging to minimize cost using Nordpool spot prices, a configurable threshold price, and configurable emergency/boost SoC levels. It re-evaluates the schedule every 60 seconds and writes a charger power-limit number entity in watts.

## Features

- **Price input:** reads the hourly `forecast` attribute of `sensor.nordpool_predict_fi_price` from [nordpool-predict-fi-hacs](https://github.com/vividfog/nordpool-predict-fi-hacs) (configurable entity and attribute). Values are c/kWh including VAT and the integration's extra fees; the default `price_unit` is `cent`.
- **SoC modes:**
  - `emergency` (default 20%): charges regardless of price below this level.
  - `boost` (default 40%): charges below this level only while the current price is below the threshold price.
  - `normal`: at or above boost and below target, picks the cheapest charging slots over the next 48 hours to reach the target SoC.
  - `idle` when target SoC is reached; `unplugged` when the vehicle-connected entity is not `on`.
- **Vehicle-connected guard:** charging is forced off unless the configured `binary_sensor`/`input_boolean` is `on`.
- **Retained target SoC:** the last valid target is persisted in Home Assistant storage, so Tesla BLE target entities that go unavailable when the car is away do not change the target.
- **Power-limit actuator:** calls `number.set_value` on a configured number entity in watts (0 pauses charging); only writes when the desired value differs from the current state.
- **60-second ticks:** uses a `DataUpdateCoordinator` refresh interval, with warning-once/re-arm diagnostics and automatic recovery from unavailable source entities.
- **Schedule sensor:** `sensor.car_charging_scheduler_mode` exposes the plan, current slot prices, cost, shortfall and unavailable inputs as attributes; `binary_sensor.car_charging_scheduler_charging` shows the desired charging state.
- **Markdown card:** a ready-to-paste dashboard card is in [`docs/markdown-card.yaml`](docs/markdown-card.yaml).

## Installation

### HACS / Home Assistant Marketplace

1. Add this repository as a custom repository in HACS / Marketplace (category **Integration**):
   `https://github.com/JariInc/homeassistant-car-charging-scheduler`
2. Install **Car Charging Scheduler**.
3. Restart Home Assistant if prompted.
4. Go to **Settings → Devices & services → Add integration** and search for **Car Charging Scheduler**.

### Manual

Copy `custom_components/car_charging_scheduler/` to your Home Assistant `config/custom_components/` directory and restart Home Assistant.

## Configuration

The setup form connects external entities and sets the charging preferences.

| Field | Description |
|---|---|
| Price entity | Sensor exposing the hourly price list (default `sensor.nordpool_predict_fi_price`) |
| Price attribute | Attribute holding `{"timestamp", "value"}` rows (default `forecast`) |
| Current battery SoC entity | Numeric state in % (0–100) |
| Target SoC entity | External numeric state in % (0–100) |
| Vehicle connected entity | `binary_sensor` or `input_boolean`; must be `on` to charge |
| Charger power-limit entity | `number` entity taking watts; 0 pauses charging |
| Threshold price entity | Numeric entity in the same unit as `price_unit` |
| Price unit | `cent` (default) or `eur` for external prices and threshold |
| Emergency SoC level | Default 20% |
| Boost SoC level | Default 40% |
| Battery capacity | Usable battery capacity in kWh |
| Charging power | Grid-side charging power in kW |
| Charging efficiency | Battery kWh per grid kWh, default 0.9 |
| Power-limit scale | Command multiplier only, default 1 (e.g. 3 for ha-elli single-phase wiring) |

Entity wiring is stored in the config entry data; tunable values are in the options flow. Saving options reloads the entry.

### Price entity format

The configured attribute must be a list of hourly objects with ISO-8601 UTC `timestamp` and numeric `value`:

```json
{
  "forecast": [
    {"timestamp": "2026-12-31T22:00:00+00:00", "value": 4.5},
    {"timestamp": "2026-12-31T23:00:00+00:00", "value": 3.8}
  ]
}
```

`value` is interpreted in `price_unit`; no VAT or fee conversion is applied by this integration. Other price sources can be adapted with a template sensor exposing the same shape.

## Entities

| Entity | Description |
|---|---|
| `sensor.car_charging_scheduler_mode` | Current mode (`unplugged`, `idle`, `emergency`, `boost`, `normal`, or `unknown`) plus plan attributes: `soc`, `target_soc`, `target_soc_stale`, `desired_charging`, `current_price`, `threshold_price`, `price_unit`, `energy_needed_kwh`, `plan_available`, `unavailable_inputs`, `shortfall_kwh`, `planned_cost_eur`, `slots`, `last_update` |
| `binary_sensor.car_charging_scheduler_charging` | Desired charging on/off; attributes `power_limit_entity_id`, `power_limit_value`, `desired_power_limit_value`, `last_command`, `last_command_error` |

`slots` rows contain `start`, `end`, `price` (display unit), `energy_kwh` (grid kWh), `cost_eur`, and `phase`.

## Markdown card

Paste the YAML from [`docs/markdown-card.yaml`](docs/markdown-card.yaml) into a **Markdown** card. It reads the mode sensor attributes directly and displays the current mode, SoC/target (including a retained-target marker), price/threshold, scheduled charging slots, planned cost, shortfall, and unavailable-input diagnostics.

## Behavior notes

- Source entities that are `unknown`/`unavailable` are treated as absent inputs and fail safe to 0 W; they never make the integration's own entities unavailable. The connected guard is checked first and short-circuits downstream SoC/target/price/threshold evaluation while unplugged.
- The last valid target SoC is retained across outages and restarts. Only if no valid target has ever been seen does the target become unusable (mode `unknown`, 0 W, emergency blocked).
- The plan picks the cheapest hourly slots by price over the next 48 hours, capped by remaining battery energy; the final slot is reported with a capped energy/cost. The target is enforced on the next 60 s tick, so at most one tick of extra energy can be delivered after reaching the target.
- No schedule data is stored beyond the target SoC; every tick recomputes from live entities.

## Development

See [`AGENTS.md`](AGENTS.md) and [`ARCHITECTURE.md`](ARCHITECTURE.md) for the design contract.

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run ty check
```

## License

MIT — see [`LICENSE`](LICENSE).

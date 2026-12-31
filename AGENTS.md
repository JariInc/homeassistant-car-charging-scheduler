# AGENTS.md — Car Charging Scheduler

This file + `ARCHITECTURE.md` are the complete working contract for agents: how to build, test and ship. There is no separate project spec file — use these two docs as the source of truth, and do not add one.

## What it is

Home Assistant **custom integration** (not a Supervisor addon) that controls a car charger power limit to minimize charging cost using a threshold price and future electricity prices from an external entity attribute. Lives under `custom_components/car_charging_scheduler/`.

The integration does not fetch electricity prices itself. It reads the **`forecast` attribute of `sensor.nordpool_predict_fi_price`** (from the [nordpool-predict-fi-hacs](https://github.com/vividfog/nordpool-predict-fi-hacs) integration by default, configurable to another entity/attribute in the same shape), reads current SoC, the charging target SoC and vehicle-connected state from external entities, and writes the configured charger power-limit number entity (0 pauses, charging power in watts otherwise). Scheduling is re-evaluated every **60 seconds**.

## Product requirements (summary)

Full detail in `ARCHITECTURE.md`. If unsure, prefer the behavior below.

- **Price input:** Nordpool Predict FI's `sensor.nordpool_predict_fi_price` `forecast` attribute (configurable entity + attribute): hourly list of `{"timestamp": ISO-8601 UTC, "value": c/kWh}` running from today's Helsinki midnight onward (realized + forecast, VAT and the integration's extra fees included). Default `price_unit` is `cent`; values are converted to €/kWh for math; thresholds use the same unit. No HTTP requests, no price cache in v1.
- **SoC inputs:** current battery SoC from a numeric HA entity; charging **target SoC from an external entity** (numeric state, %). Both must be 0–100. Current SoC has no cached fallback: `unknown`/`unavailable`/missing/invalid while connected yields fail-safe 0 W and mode unknown. Target SoC is the confirmed exception: the integration **retains the last valid target** (persisted via `Store`, loaded before first refresh) when the external target entity is `unknown`/`unavailable`/missing, so Tesla BLE outages do not change the target; only if no valid target was ever seen is charging blocked (mode unknown, 0 W). An available-but-invalid target value (non-numeric or outside 0–100) does not overwrite the retained target and fails safe to 0 W/mode unknown.
- **Configurable SoC levels:**
  - `emergency` (default **20 %**): while SoC is below this, charge **regardless of price**, up to `min(emergency, target)`.
  - `boost` (default **40 %**): while SoC is below this (and above emergency), charge **only while the current price is below the threshold**, up to `min(boost, target)`. The comparison is strict `<`.
  - **Normal** charging: when SoC is at/above `min(boost, target)` and below target, use the **next 48 hours** of prices and pick the **cheapest slots** needed to meet the target SoC.
- **Target cap:** no mode ever charges above the external target SoC; `target <= current SoC` means idle/off.
- **Threshold price:** required external numeric entity (`threshold_price_entity_id`); same unit as `price_unit`. There is no static threshold option; an unavailable entity leaves boost off.
- **Vehicle-connected guard:** required external entity (`connected_entity_id`, `binary_sensor` or `input_boolean`); charging is forced off (mode `unplugged`, 0 W) unless its state is `on`, including below emergency SoC. This check runs first and short-circuits: while unplugged, unavailable SoC/target/price entities are not evaluated or warned about (Tesla BLE entities commonly go unavailable when the car is away).
- **Configurable battery/charger values:** static options for usable battery capacity (kWh), charging power (kW), charging efficiency (0–1, default 0.9) and `power_limit_scale` (default 1, command multiplier for e.g. ha-elli single-phase wiring).
- **Control output:** one configured external `number` power-limit entity in **watts** (confirmed). Desired value is `round(charge_power_kw × 1000 × power_limit_scale)` W when charging and `0` W when not charging. The integration calls `number.set_value` only when the desired value differs from the entity's numeric state; service failures are logged and retried naturally on the next 60 s tick.
- **(Re)scheduling:** every 60 seconds, as the coordinator's `update_interval`; options changes reload the entry and trigger an immediate refresh.
- **Observability:** one mode sensor (`unplugged` / `idle` / `emergency` / `boost` / `normal`) whose attributes carry the current plan, and one charging binary sensor. One device per config entry; English entity ids with translations (en, fi).
- **Dashboard:** the current schedule is shown in a standard Home Assistant **Markdown card** using the mode sensor's `slots`/summary attributes; a ready-to-paste card lives in `docs/markdown-card.yaml`. No extra entity or pre-rendered markdown attribute is created.
- **Fail-safe:** connected not `on` (including `unknown`/`unavailable`) → `unplugged`, 0 W; connected `on` but current SoC unreadable/invalid → mode unknown, 0 W; target unreadable uses the retained last valid target (`target_soc_stale: true`), and only with no retained target does mode become unknown/0 W (emergency cannot enforce the target cap without any target); missing price data → 0 W except emergency charging (which needs connected `on`, valid SoC and a usable target and ignores price/threshold); source entity outages never mark the integration's own entities unavailable or crash the coordinator; logs are deduplicated per outage and re-arm after recovery.
- **Raspberry Pi:** pure math, no polling of history, no unnecessary dependencies; only the tiny target-SoC Store is persisted.

## Stack

- **Python:** Same version as Home Assistant's minimum — HA 2026.12 → Python ≥ 3.14.2 (`requires-python` in `pyproject.toml`, `.python-version` 3.14). Check `hassfest` / HA core requirements before adding syntax.
- **Package manager:** `uv` (`uv sync`, `uv run`, `uv add`). No `pip`/`venv`/`poetry`.
- **Type checking:** `ty` in strict mode = the rules raised to `error` under `[tool.ty.rules]` in `pyproject.toml` (ty has no `--strict` flag). Every function is typed; no `Any` leaks at boundaries.
- **Tests:** `pytest` + `pytest-asyncio` (HA style). **100% unit coverage required** — no new code without tests.
- **Lint/format:** `ruff` (`uv run ruff check .` and `ruff format --check .`), same HA core rule set as the kulutusvaikutus integration.
- **Audit:** `uv run pip-audit` in CI. The same five advisories are ignored as in kulutusvaikutus: four orjson advisories (`PYSEC-2026-4403/4404/4405/4406`) and Pillow `CVE-2026-137940` (GHSA-rr9w-vmjp-9cg9). Both arrive only through the HA test harness; drop the ignores when fixed releases ship.
- **HA tooling:** `hassfest` and the HACS action (`hacs/action` in `validate.yml`, the catalog's own checks) must pass, without `ignore`. Follow HA developer docs: https://developers.home-assistant.io/
- **HA API facts (2026.10+):** config-flow schemas use `probatio`, not `voluptuous`; `async_setup_entry` returns `bool`; the test harness `pytest-homeassistant` versions track HA releases — its version must match the HA release tests run against (currently 2026.12.3, which the integration itself targets; the old `pytest-homeassistant-custom-component` is broken and retired, do not reinstall it).

## Code conventions

- Async-first; HA integration code runs in HA's event loop. Never block it (no sync I/O, no `time.sleep`). When touching `async_setup_entry` or anything it calls synchronously, check for blocking calls — e.g. `ZoneInfo(...)` (reads the tz database from disk; build zones only once as module-level constants, `const.HELSINKI`), `open()`, `os.stat`, `requests`.
- Use one `DataUpdateCoordinator` per config entry, shared by all entities, as the single planner and publisher of results. `update_interval = timedelta(seconds=60)` is the scheduling contract; do not add per-entity timers.
- All external price data is read from HA state attributes; **no HTTP client is needed** in v1. If a future feature adds HTTP, use `hass.helpers.aiohttp_client.async_get_clientsession(hass)` and justify the dependency.
- Config via `config_flow.py` (UI). Validate in the flow; `async_setup_entry` trusts the stored entry except for `ConfigEntryNotReady` when a required entity is missing or has the wrong domain (`ARCHITECTURE.md` §9). Entities that exist but currently have `unknown`/`unavailable` state are accepted (e.g. Tesla BLE target SoC when the car is away) and handled fail-safe at runtime.
- State lives in `entry.runtime_data`. The plan and all inputs are recomputed from live entities every tick; the **only persisted state is the last valid target SoC**, stored in a versioned HA `Store` (`car_charging_scheduler_<entry_id>_target`, saved on change with a delayed save flushed on unload, loaded during `async_load()` before first refresh, deleted in `async_remove_entry`). A corrupt/missing stored value is ignored and treated as no retained target; it never blocks setup.
- Actuation: call `number.set_value` through `hass.services.async_call` from `controller.py`, never by writing entity state directly. Only write when the desired watts value differs from the current numeric state. Never let a failed service call crash the coordinator.
- Type everything: config entries, coordinator data, dataclasses for slots and plans (`PriceSlot`, `PlanSlot`, `ChargingDecision`). Never coerce `unknown`/`unavailable`/missing to a numeric zero or reuse a previously cached source value — **except the confirmed retained target SoC** — treat unavailable inputs as absent and publish the corresponding fail-safe decision, `target_soc_stale` and `unavailable_inputs` diagnostics.
- Efficient math: planning over at most ~48 hourly slots is O(n log n) per tick; no history scans, no growing in-memory caches.
- Timezone: slot instants are **UTC-aware** (`datetime`) in the pure modules and comparisons; display/local scheduling uses `Europe/Helsinki` (`const.HELSINKI`). Parse external timestamps with offsets to UTC and handle DST explicitly — Python compares the two fall-back-hour instants as equal when they share a Helsinki tzinfo, so local-aware datetimes must never be dict keys or equality operands.
- Terminology: **Home Assistant Marketplace**, not HACS — HACS is the old name of the same store, so docs, README, translations and PR text say *Marketplace*. The release asset keeps its `hacs.json` filename; that is the file format the Marketplace reads.
- Markdown docs (`README.md`, `docs/`, `ARCHITECTURE.md`): write a multi-term formula with GitHub's math extension — `$...$` inline and `$$...$$` blocks in KaTeX/MathJax syntax (`\frac`, `\sum`, `\begin{aligned}`, `\text{}`), not ASCII formulas or `text` code blocks. A one-line relation (`a = b + c`) may stay a code span. Code spans stay for what is literal: entity ids, attribute names, units and YAML.

## Layout — see `ARCHITECTURE.md` §3 for responsibilities

```text
custom_components/car_charging_scheduler/
  __init__.py      # async_setup_entry / async_unload_entry, entity checks, reload listener, remove stored target on entry removal
  manifest.json    # hassfest-compliant
  config_flow.py   # UI setup + options (probatio schemas)
  const.py         # keys, modes, units, defaults
  coordinator.py   # 60 s tick, state reads, target SoC Store load/save, calls planner and controller, publishes data
  prices.py        # pure parser for the price entity attribute -> PriceSlot list
  planner.py       # pure mode decision + cheapest-slot planner (no HA deps, no I/O)
  controller.py    # power-limit number actuation (desired W vs actual, set_value retry next tick)
  sensor.py        # mode/plan sensor (including unplugged state)
  binary_sensor.py # charging binary sensor
  strings.json
  translations/en.json, fi.json
  brand/icon.png, icon@2x.png
docs/
  markdown-card.yaml      # ready-to-paste Markdown card showing the current schedule
tests/
  conftest.py             # fixtures + real price snapshot loaders
  fixtures/               # captured external price attributes + expected plans
  test_planner.py         # pure mode/planning math + fixture validation
  test_prices.py          # attribute parsing, malformed/partial payloads
  test_coordinator.py     # 60 s ticks, inputs, fail-safe, service failures
  test_config_flow.py     # setup/options validation
  test_sensor.py          # mode sensor + charging binary sensor attributes
  test_init.py            # setup, ConfigEntryNotReady, unload, options reload
  test_translations.py    # strings.json vs every locale
  test_markdown_card_docs.py      # card YAML references valid entities/attributes/slot fields
.github/workflows/ci.yml         # tests, audit, lint, type check, hassfest
.github/workflows/validate.yml   # hacs/action, the checks the catalog review runs
```

`planner.py` and `prices.py` have **no HA imports** so they are unit-testable without a running HA.

## Common commands

```bash
uv sync
uv run pytest  # coverage gate and report are in pyproject's addopts
uv run ruff check . && uv run ruff format --check .
uv run ty check
uv run pip-audit --ignore-vuln PYSEC-2026-4403 --ignore-vuln PYSEC-2026-4404 --ignore-vuln PYSEC-2026-4405 --ignore-vuln PYSEC-2026-4406 --ignore-vuln CVE-2026-137940
python3 -m script.hassfest  # inside HA dev checkout, or via hassfest action
# local, without an HA checkout (SELinux hosts need label=disable; a plain bind mount is denied):
docker run --rm --security-opt label=disable -v "$PWD:/github/workspace" ghcr.io/home-assistant/hassfest
```

## Testing rules

- Unit tests must cover every branch (100% coverage gate).
- Target persistence tests mirror kulutusvaikutus's Store tests: call `coordinator.async_flush()` before simulating a restart/cold start, and assert the stored last valid target survives `async_load()` and is removed with the entry.
- Markdown-card documentation test: parse `docs/markdown-card.yaml` (or assert its text) and verify the referenced entity id, attribute names and slot fields match the sensor implementation/const contract, so renaming an attribute cannot silently break the shipped card. The card snippet must cover the normal schedule, unplugged/idle/unknown messages, retained target indication and unavailable-input diagnostics.
- **Validation tests use captured real payloads:** `tests/fixtures/` holds captured Nordpool Predict FI `forecast` attributes (e.g. `forecast-<YYYY-MM-DD>.json`, the raw attribute list with timestamp and extra-fee provenance documented alongside) and expected plan JSON for representative SoC/threshold scenarios. The parser/planner tests pick these up; do not replace them with synthetic-only tests. Real payloads must cover a normal day and a DST changeover day (March/October), including the realized→forecast transition.
- HA tests use the `hass` fixture from `pytest-homeassistant`; custom integrations are enabled there by default, no wrapper fixture needed. Publish entity states with `hass.states.async_set(...)`, mock the `number.set_value` service with `async_mock_service` / monkeypatch `hass.services.async_call`, and advance the coordinator with a fake clock (`monkeypatch dt_util.utcnow` + `async_fire_time_changed`). Test that `number.set_value` is called **only when the desired watts differ** (including writing `0` to pause) and retried after a failed call on the next tick.
- Edge tests: mode precedence (`unplugged` before all SoC modes, connected check short-circuiting missing SoC/target) and exact boundaries (`== emergency`, `== boost`, `== target`), target below emergency/boost, boost strict threshold equality, emergency with no prices, normal greedy selection and tie-breaking, current slot clipped to remaining time, shortfall when the 48 h window cannot meet the target, negative prices, missing/malformed attribute rows, connected entity off/unknown/unavailable even below emergency, target SoC `unknown`/`unavailable` while connected (uses retained target with `target_soc_stale: true`; no retained target → mode unknown/0 W, emergency blocked; recovery without reload; available-but-invalid value does not overwrite retained target), current SoC `unknown`/`unavailable` while connected (0 W, no cached fallback, emergency blocked), target cache load/save/flush/corruption/removal, threshold unavailable (boost only), price entity/attribute unavailable (normal/boost only), power-limit number unavailable, SoC/target out of range/non-numeric, warning-once/re-arm behavior with no per-tick log spam, config flow accepting an entity that is currently `unknown`/`unavailable`, `number.set_value` failure retry, DST boundaries, options reload.
- HA's `Store` works in memory within a test but its delayed save does not fire under `async_fire_time_changed`: call `coordinator.async_flush()` before a cold-start check, like kulutusvaikutus. No HTTP mocking is needed in v1.
- The 24 h soak test on a Raspberry Pi is still outstanding.

## CI / release

- GitHub Actions on every push/PR: tests → audit → lint → type check → hassfest, plus the HACS action (`validate.yml`, also nightly). The test job uploads `coverage.xml` to Coveralls (`coverallsapp/github-action`, the workflow token as the repo token, no secret; `base-path` maps the XML's bare filenames onto the repository), which feeds the dynamic coverage badge.
- Dependabot (`.github/dependabot.yml`) opens weekly PRs for pinned Actions and for the uv dev toolchain (HA test harness grouped separately from lint/type tooling); CI gates them like any PR.
- **Every change lands as a pull request into `main`; do not push commits straight to `main`.** Branch from `main`, push the branch, `gh pr create`, wait for green CI, then squash-merge. GitHub's automatic release notes list exactly the pull requests merged since the previous tag, so a direct commit would be invisible in them.
- The **PR title is the release-note line**: write it as an imperative summary ("Add boost mode threshold entity"), not "Fixed stuff". Label the PR `enhancement`, `bug`, `documentation` or `dependencies` so `.github/release.yml` groups it; an unlabelled PR falls into "Other".
- The **PR body carries the closing keyword** — `Fixes #<n>`, one per line for several issues — so the squash-merge closes each issue and links it to the release. Never close an issue by hand when the PR that fixes it lacks the keyword; edit the PR body instead. `gh pr merge --squash` keeps the body's keywords in the commit message.
- **Never publish a release or push a version tag unless the maintainer asks for it in the current request.** Opening and merging pull requests is fine; tagging, `gh release create`, re-uploading release assets and similar release actions need an explicit ask each time.
- Release (only on request): bump `version` in **both** `custom_components/car_charging_scheduler/manifest.json` and `pyproject.toml`, run `uv lock` (CI's `uv sync --locked` fails without it), merge, push a tag `v<version>`. `.github/workflows/release.yml` re-runs the CI gate, refuses a tag that does not match the manifest, zips `custom_components/car_charging_scheduler` (the release asset named in `hacs.json`: `car_charging_scheduler.zip`) and publishes the GitHub release with GitHub's automatically generated notes (`.github/release.yml` groups merged pull requests by label; notes never include direct commits, which is why every change goes through a PR). MIT licensed.
- Never merge with red CI or <100% coverage.

## Guardrails

- Do not add dependencies lightly: prefer HA built-ins and stdlib. v1 needs no runtime dependencies beyond Home Assistant.
- Do not change public entity names/units or config keys without a migration note.
- Keep the 60-second rescheduling contract: no event-driven immediate actuation unless the maintainer changes `ARCHITECTURE.md` §11. The tick is the safety net that bounds any overshoot.
- Never actuate the charger from entity code; only `controller.py` issues `number.set_value` services, and only on a desired/actual mismatch.
- Never cache or infer missing source values except the confirmed retained target SoC: `unknown`, `unavailable`, missing and out-of-range inputs are handled per the fail-safe matrix in `ARCHITECTURE.md` §9, always resolving to 0 W when charging cannot be safely determined.
- When a piece of functionality is removed, delete it completely: no dead code, branches, config keys, translation strings, tests or docs may mention it afterwards (`grep -rni` the feature's name across `custom_components/`, `tests/`, `README.md` and `ARCHITECTURE.md`), and revise the matching `ARCHITECTURE.md` §11 decision instead of leaving the old one standing.
- Do not do file or network I/O in `planner.py` or `prices.py`.
- When a requirement in the summary above is ambiguous, implement the confirmed decision from `ARCHITECTURE.md` §11 (or the simplest HA-idiomatic option if none applies), and note the assumption in the PR.

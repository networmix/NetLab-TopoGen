# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.9.0.dev1] (Unreleased)

### Added

- **Recipes**: `run` and its steps take and return built NetLab-Model models. Recipes can share a starting model without rebuilding it.
- **Recipes**: Use `netlab_topogen.split_capacity` to divide each direction's link budget among its wires in whole units, assigning any remainder by wire name and refusing fractional budgets.
- **Geography**: Generate a model document from local Census archives with `geography_from_census` and reuse it with `geography`. The Census step also records each metro's ring radius. Both steps distinguish cities, highway segments and metro access fibres. A corridor's length includes access fibres, but highway cuts select only segments.
- **Geography**: The Census step lists in `attrs.metros` the metros whose circle holds either end of each highway segment or access fibre, so a failure law can leave metro roads out with an ordinary selector.
- **Geography**: Load places, tagged highway segments and corridors with the `geography` recipe step. It checks that the file and recipe use the same length unit.
- **Sites**: Generate PoPs and explicitly placed data centres with the `sites` recipe step. Each site has its own same-named physical place inside the metro.
- **Site links**: Connect PoPs and data centres with `site_links`, using positive recipe capacities and stable, endpoint-based names. Local cables follow metro ring arcs. All link metrics round the effective carrier length in kilometres up, with a minimum of 1.
- **Sites**: Generate PoPs and explicitly placed data centres at tagged, named metro places with the `sites` recipe step, without writing links. A metro named twice in `dc_at` is refused.
- **Traffic**: Generate uniform, gravity or hose demands with the `traffic` recipe step, or restore a matrix from a saved model. Seeded generation uses DC address order. Gravity and hose read metro centres without using route lengths.
- **Sizing**: Provision plain site links from directed traffic with the `sizing` recipe step. Without an explicit quantum, fractional requirements round up to a whole model unit before wiring.
- **Site blueprints**: Load SingleRouter, Clos, Dragonfly and CustomG4 site designs from the packaged NetLab-Model library, with device roles, edge devices, fabric links and their optics.
- **Wiring**: Use the `wiring` recipe step to attach site designs and pair their edge devices. Each named site link becomes a holder whose wires keep its kind, carrier and exact budget in each direction.
- **Equipment**: Use the `equipment` recipe step to assign platforms by device role and fit optics to each end of a site wire without changing the wiring or fabric optics.
- **Ports**: Use the `ports` recipe step to write city and corridor port circuits and assign ports to line cards in wire-name order. The step refuses link rules matching on `via` or `via.*` that reach a rewritten wire before or after its carrier changes.
- **Model recipes**: The final build-record entry includes `failure_pools` with the failure-law counts and total highway segment length. The returned model is unchanged.

### Changed

- **BREAKING**: **Geography**: Census corridors follow a new rule. Metros attach to the connected piece of the road network with the most road length. Each metro proposes its `k_nearest` nearest metros, and further pairs are added in order of road distance until all metros are connected and, with three or more metros, the loss of any one corridor leaves them connected. With no settings, the national archives give 30 metros and 58 corridors.
- **BREAKING**: **Geography**: Census settings for distances and radii use `units.length`, as do generated carrier lengths and metro radii. `snap_precision` defaults to 0.01 km or 10 m. `max_edge` and `max_corridor_distance` only constrain proposed nearest neighbours and have no limit by default. Ambiguous nearest road vertices and shared metro anchors are refused.
- **BREAKING**: **Traffic**: Generation uses `dc_power`, `rate_per_power`, `rounding`, `min_distance` and `matrix`. Power is in watts. Rates and rate increments use the model's rate unit, and distances and `attrs.euclidean_distance` use the model's length unit. Hose and gravity both exclude same-metro pairs when requested. Hose refuses infeasible margins.
- **BREAKING**: **Ports**: Component `attrs.ports` and `attrs.slots` set per-unit limits. Line cards require an explicit `ports_per_card` layout. The built-in CoreRouter 16-slot limit and default 32-port card layout are removed.
- **BREAKING**: **Recipes**: Entry errors include a structured `RecipePosition` and identify the entry's index in diagnostic notes.
- **Command**: The Census settings reader refuses duplicate keys with file positions.
- **Recipes**: Read captured model files directly with NetLab-Model, keeping their original source locations. Build records hash the canonical written YAML.
- **Model recipes**: Read model lengths, rates and capacities as written decimals. Calculate traffic offers, shares and pair rounding from decimal recipe settings without intermediate floating-point rounding.
- **Dependencies**: Install the `geography` extra to generate from Census ZIP files. Reading a frozen geography needs only the base installation.
- **Dependencies**: Require NetLab-Model 0.3 (`netlab-model>=0.3.0.dev1,<0.4`). Neither analysis engine is installed by TopoGen.
- **Bandwidth resolution**: The solver refuses a positive generated capacity below the fixed quantum, including after a circuit cut. Set a finer `units.resolution` as indicated in the refusal.
- **Dependencies**: The `geography` extra no longer installs `contextily`.

### Removed

- **BREAKING**: **Command**: Remove `netlab-topogen info`, `netlab-topogen build`, `build.sh` and the scenario configuration file. `netlab-topogen generate` takes `--uac-polygons`, `--tiger-roads`, `--conus-boundary`, optional `--settings FILE`, and `-o` and writes model geography.
- **BREAKING**: **Geography**: Remove the settings `min_edge_length_km`, `filter_largest_component`, `require_connected` and `min_largest_component_fraction`. Short road edges stay in the road network, metros always attach to its largest piece, and the corridor network is always connected.
- **BREAKING**: **Python API**: Remove `netlab_topogen.scenario`, `.validation`, `.library`, `.visualization`, `.blueprint_viz`, `.context`, `netlab_topogen.config.TopologyConfig`, and `build_integrated_graph`, `save_to_json`, `load_from_json`, `assign_risk_groups` and `extract_corridor_graph`. Build models with `netlab_topogen.run`.
- **BREAKING**: **Python API**: Remove the public modules `netlab_topogen.config`, `.corridors`, `.geo_utils`, `.highway_graph`, `.integrated_graph`, `.log_config`, `.metro_clusters`, `.naming`, `.numeric` and `.roles`. The remaining helpers are internal. Remove the `wiring` split option.

## [0.7.0] - 2026-11-04

### Changed

- **Dependencies**: Require `ngraph>=0.27.0,<0.28`.

## [0.6.1] - 2026-10-29

### Changed

- **BREAKING**: **Dependencies**: Require `ngraph>=0.26.0,<0.27`, which chooses the bandwidth unit `q` once from a static bound.

## [0.6.0] - 2026-10-27

### Fixed

- **Build**: Write the scenario and then each artifact atomically after validation; a refused build no longer replaces `*_network_graph.json`.
- **Scenario**: DC devices carry their own site's power as `mw_per_dc_region`; 0.5.2 wrote the global default even with overrides.
- **Sizing**: Use exact budgets and written-value optic ceilings; capacities and counts may change, including with `quantum_gbps: 0`.
- **Validation**: Check optic coverage with the same exact rule as the build; 0.5.2's float product could refuse a sufficient count.

### Changed

- **BREAKING**: **Package**: Install `netlab-topogen`, import `netlab_topogen`, and run `netlab-topogen`.

- **BREAKING**: **Dependencies**: Require `ngraph>=0.25.0,<0.26`; NetLab-TopoGen no longer depends on `netgraph-core` directly.
- **BREAKING**: **Traffic**: `traffic.flow_policy_config` takes NetGraph 0.25 preset names, case-sensitive; `TE_WCMP_UNLIM` is `TE_MAXFLOW_UNLIM`.
- **BREAKING**: **Traffic**: Uniform traffic is one demand per ordered pair of distinct DC sites; a single DC site with traffic is refused.
- **BREAKING**: **Traffic**: `mw_per_dc_region_overrides` refuses keys naming no metro or DC site, and negative powers, even with traffic off.
- **BREAKING**: **Workflows**: Use NetGraph 0.25 step keys (`workers`, `failure_trace`, `outputs`, `alpha_tolerance`); drop `alpha_from_field`.
- **BREAKING**: **Scenario**: Demands carry `preset` instead of `flow_policy`; workflow steps use NetGraph 0.25 keys.
- **BREAKING**: **Scenario**: One node group per site (`metro1/dc1`, not `metro1/dc[1-2]`); NetGraph expands the same network.
- **BREAKING**: **Python API**: `build_scenario(graph, config, library)` returns a `Build` and writes no files; pass `load_library(path)`.
- **BREAKING**: **Python API**: `validate_scenario(text, components)` returns a `Validation` with the issues and NetGraph's prepared scenario.
- **BREAKING**: **Python API**: `import netlab_topogen` no longer loads Matplotlib or drawing code; import `netlab_topogen.visualization` to draw.
- **BREAKING**: **Traffic**: Update `--debug-dir` readers for site demands with `source`, `target`, `volume` and `preset`.
- **Validation**: Run NetGraph's `prepare` with every demand set bound; refuse discarded traffic; check DC capacity on resolved demands.
- **Workflows**: Check a library workflow only when the configuration selects it; an unused broken entry no longer stops builds.
- **Build**: Report all unknown components in one error, after sizing errors; invalid optic capacities name the link end and optic.
- **Internal**: Build through read-only stage records in new `netlab_topogen.scenario` modules; sizing no longer calls NetGraph-Core.

### Added

- **Python**: Support Python 3.14, including the free-threaded build; CI tests Python 3.11 to 3.14.
- **Python API**: Add `netlab_topogen.library.load_library`, and `write_scenario` and `write_artifacts` in `netlab_topogen.scenario`.

### Removed

- **BREAKING**: **Config**: Remove `build.tm_sizing.flow_placement`; sizing always splits equally over equal-cost routes. Delete the key.
- **BREAKING**: **Python API**: Remove `validate_scenario_yaml` and `validate_scenario_dict`; use `netlab_topogen.validation.validate_scenario`.
- **BREAKING**: **Python API**: Remove the `get_builtin_*` library getters and `load_user_library`; use `netlab_topogen.library.load_library`.

## [0.5.2] - 2026-10-25

### Fixed

- **Workflows**: Derive failure-sampling seeds from the scenario seed instead of fixing the placement step at 42.

### Changed

- **Docs**: Explain installation, configuration and scenario generation in a standalone pipeline guide.

## [0.5.1] - 2026-10-25

### Changed

- **Dependencies**: Require `ngraph>=0.24.1,<0.25.0` and `netgraph-core>=0.10.0,<0.12` to stay on the supported NetGraph API.

## [0.5.0] - 2026-10-04

### Fixed

- **Geography**: Preserve alternate highway routes and their risks through generation and build; remove metro-order dependence from nearest-neighbor selection and fix coordinate-system handling.
- **Traffic**: Distribute uniform traffic between DC sites; make gravity partner selection independent of metro ordering and jitter reproducible. Reject impossible or unconverged hose fits and preserve small demands when rounding is disabled.
- **Capacity**: Size each corridor for peak directional load and match NetGraph's DC-pair traffic distribution. Check each demand set against actual external DC capacity, including regex-selected endpoints.
- **Routing**: Honor configured minimum link costs without changing geographic distances.
- **Hardware**: Apply striping and optic counts to the correct devices and link endpoints, respecting one-to-one site connections, hardware overrides and disabled risk groups.
- **Blueprints**: Restore missing Dragonfly links, include nested dependencies and reject cycles. Diagrams now show the expanded device network.
- **Workflows**: Honor `traffic.matrix_name`, use `design_analysis_brief` consistently, and allow `empty` as a no-failure policy.
- **Build**: Validate scenarios before replacing output YAML; preserve existing files on failure. Batch builds now return a failure status if any configuration fails.
- **Docs**: Correct installation instructions to use this repository on GitHub.

### Changed

- **BREAKING**: **NetGraph**: Require `ngraph>=0.24.0` and `netgraph-core>=0.10.0`. Generated YAML uses `demands` and `failures`; update tools that read these sections.
- **BREAKING**: **Workflows**: In `lib/workflows.yml`, replace `step_type` with `type` and `matrix_name` with `demand_set`; remove `placement_rounds`, `acceptance_rule`, `seeds_per_alpha` and `baseline`. Custom workflows are validated before output.
- **BREAKING**: **Failures**: Custom rules in `lib/failure_policies.yml` must use `scope`, `mode` and `match`.
- **BREAKING**: **Blueprints**: Replace `{var}` link selectors in `lib/blueprints.yml` with `$var` or `${var}`.
- **BREAKING**: **Traffic**: Use preset names in `traffic.flow_policy_config`. Capacity sizing now rejects unsupported demand endpoints instead of silently skipping their traffic.
- **BREAKING**: **Graphs**: Regenerate saved graphs with `topogen generate`; corridor JSON now requires a `MultiGraph` with explicit edge keys.
- **BREAKING**: **Config**: Remove ignored metadata, road-processing controls, `edge_select`, component assignments/library fields and scenario overrides. See the [current schema](topogen/schemas/topogen_config.json) for supported settings.
- **BREAKING**: **Optics**: Define each direction explicitly with `local->remote` mappings; reverse assignments are no longer inferred. Use `role|role` strings for link role selectors.
- **Validation**: Reject ambiguous or invalid configuration, including duplicate metro overrides, fractional integer fields, non-finite numbers and unmatched forced metros. Geographic calculations require a projected CRS in metres.
- **Build**: Reuse generated traffic and the expanded device network across capacity checks, hardware assignment and output.

### Added

- **Superset**: Add workspace setup and check commands.

### Removed

- **BREAKING**: **Python API**: Remove `topogen.scenario_builder`; use `topogen.scenario.build_scenario` and `RunContext` for output paths. Pass visualization settings explicitly.
- **BREAKING**: **Python API**: Remove point/bearing utilities, `MetroCluster` distance/overlap/array helpers, `TopologyConfig.summary()` and singular/list/filter component helpers. Use `get_builtin_components()` for components and `topogen info` for configuration summaries.

## [0.4.0] - 2026-03-15

### Changed

- Switch to the MIT license.

## [0.3.1] - 2025-12-07

### Fixed

- **TM Sizing**: Parallel edges (striped corridors) between metro pairs now sized independently. Previously, only one edge per metro pair was updated during TM-based capacity sizing, leaving striped links undersized.

## [0.3.0] - 2025-11-XX

### Changed

- Initial versioned release with TM-based capacity sizing.

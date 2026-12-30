# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.11.0] - YYYY-MM-DD

A recipe can raise the capacity of chosen links and give all traffic between two data
centres one uncertain growth factor. `sizing` follows the shortest paths through each
PoP, so the same recipe can give the links of a site other capacities. Misspelt names in
equipment maps, which 0.10.1 ignored, are now refused. NetLab-TopoGen 0.11.0 needs
NetLab-Model 0.5.0.

### Changed

- **Capacities from `sizing`**: **BREAKING** the step follows the shortest paths through
  individual PoPs and data centres and respects the transit policy of each domain.
  Before, a second PoP got half the load just because it served the same city. Local
  links cover their own load even when the configured factors are small. If traffic
  takes a link that the step cannot size, it names the link and stops. See [the ECMP
  requirements](docs/recipes.md#size-site-links-from-traffic).
- **`sizing` for other routing**: **BREAKING** without `split_over_pops` the step
  assumes ECMP by metric, and a recipe is refused if the routing of the finished model
  divides the traffic in another way. Before, the capacities silently fitted ECMP, which
  can leave a PoP with little capacity. State `split_over_pops: even` for a controller
  that uses every PoP of a city, or `ecmp` for capacities by the shortest paths. See
  [Traffic of a city with several
  PoPs](docs/recipes.md#traffic-of-a-city-with-several-pops).
- **Census geography**. Every road junction has its coordinates, so a map draws the
  roads without gaps. Before, a junction whose place followed from the road lengths was
  written as `{}`. The generated file and its digest change. Each city names the source
  of the map in `attrs.data_source`. In a map saved by an earlier version, generate it
  again or add the attribute yourself. See [Read a geography
  file](docs/geography.md#read-a-geography-file).
- **Road classes**. **BREAKING** `geography_from_census` refuses a class in
  `highway_processing.highway_classes` that no road of the archive has, such as
  `"S1100, S1200"` written as one name. Before, the class was ignored if another one had
  roads. Correct it or take it out of the list.
- **Wires of a fixed capacity**: **BREAKING** `wiring` with `wire_capacity` still gives a
  link whole rounds first, with one wire on every edge device of a site. It now divides
  the wires that remain equally over halls, then over the racks in them and any other
  parts of the site, as far as these have devices. Before, both wires of a link could end
  in the same hall, or in the larger of two racks, and one failure took the whole link.
  Wires move only at sites of your own design with parts of different sizes or with
  several levels, and a router in a small rack can need more ports. If your racks do not
  fail as a whole, write their routers beside each other to share the wires evenly. See
  [wires of a fixed capacity](docs/recipes.md#wires-of-a-fixed-capacity).
- **Refusals for missing ports**: `equipment` and `ports` also name the links that use
  the ports of the device. See how to
  [move the end of a wire](docs/recipes.md#move-the-end-of-a-wire).
- **Traffic recipes**. **BREAKING** In the `traffic` step, change `model: hose`
  to `model: random_hose` and rename the optional `hose` settings block to
  `random_hose`. Each sample draws one symmetric matrix. The same seed and
  settings give the same matrices as before.
- **Installation**: **BREAKING** Require `netlab-model>=0.5.0,<0.6`. Recipes whose
  model has `mitigation_time`, or another form that NetLab-Model removed, are
  refused. See the
  [changes of NetLab-Model](https://github.com/networmix/NetLab-Model/blob/v0.5.0/CHANGELOG.md).
- **Names in equipment maps**: **BREAKING** `equipment` and `ports` refuse a name in
  `platforms`, `optics` or `ports_per_card` that matches nothing in the model. The
  error gives the name, which you then correct or remove. If you use one map for
  models with different roles or platforms, write `unused_names: allow`. See
  [one table for several designs](docs/recipes.md#one-table-for-several-designs).
- **Library optics**: **BREAKING** `800G-DR4` and `1600G-2xDR4` state their
  `attrs.capacity`, 800 and 1600. A component of the model with one of these names
  can now set its own price and power, and `wiring` refuses it unless it states the
  same capacity. See [site blueprints](docs/recipes.md#site-blueprints).
- **Recipes in Python**: `run` checks the form of every entry before it calls the
  first step. In 0.10.1 the steps ahead of a malformed entry or an unknown step had
  already run by then. A recipe given as a generator is read to its end first.
  When a step runs with an unknown option, the error names the step and the
  option and lists the options the step accepts.
- **`ports`**: the error for a link without `via` names the link and says what to
  write.
- **Faster models from `equipment` and `ports`**. The steps write platforms into the
  sites, and optics and circuits into the wires. Before, a wire got a rule from each step.
  Models build faster and their files are smaller, and the generated file and its digest
  change. Two things differ for your own steps and later edits:
  - Read these values from the records or from the tables of the model, not from `rules`.
  - A device that joins a family after the step, for example when `with_vars` raises its
    `count`, now gets the platform of the family.

  See [equip a wired network](docs/recipes.md#equip-a-wired-network).

### Fixed

- **Places in refusals of `add`**. A refusal leads to the recipe step that wrote the
  conflicting value or rule. Before, it could name a rule of the `add` step that does not
  exist, or a record that another step had written.
- **Tables from variables**. A recipe with an `add` step accepts a start model whose whole
  `network.nodes` or `network.links` is read from a variable. Before, it stopped with an
  `AttributeError`.
- **Fabric optics by end**. `fabric_optics` finds the optics of an end under every name that
  the model reads as this end, such as `/A` beside `A`, also for a link inside a link.
  Before, the step refused such links, and with them many that an earlier `equipment` step
  had equipped. An end that the map does not name, or that has the optics of the map
  already, stays as it is written, so a count from a variable still follows the variable.
  The exception is a link whose `hardware` is one variable with the optics of each end: if
  the step replaces one of them, it writes both into the link, and the other no longer
  follows the variable.
- **The same `equipment` step twice**. The second one leaves the model as it is. Before, it
  added rules that repeat the first, or wrote one optic for both ends in place of one for
  each, so that other rules could select the link.
- **Platform size**. `equipment` refuses a device whose installed optics
  exceed its declared port count, even in a recipe that ends before `ports`.
- **City roads**. Census generation divides shared roads and access fibres at
  city boundaries. Regenerate saved geography and check selectors that name
  individual segments before running a new [failure study](docs/geography.md#select-highway-and-metro-carriers).

### Added

- **Fewer road segments**: the setting `corridors.max_joined_length` of
  `geography_from_census` joins neighbouring road segments up to a length. Lengths,
  cities and all places with coordinates stay, and a joined segment keeps within 500 m
  of its road. Failure laws that depend on the number of segments change, and so do
  rules that select segments by their length. See [join road
  segments](docs/geography.md#join-road-segments).
- **Cities to leave out**: `clustering.exclude_metro_clusters` of
  `geography_from_census` leaves out the cities whose names match its patterns, and the
  next largest take their places. If cities are too far from the road network, the error
  now names all of them and says how to go on. Before, it named the first one. See
  [cities without a connected road](docs/geography.md#cities-without-a-connected-road).
- **Lists of links**: `read_links` reads a network from CSV, text or undirected GML and
  detects which of them it is. It names the line of an error and says which measurements
  are missing. It also groups nodes by the distance between their positions, so that
  each group can become one place.

- **Links on one device**: with `wire_capacity`, the record of `wiring` lists the links
  that have a single wire at a site with several edge devices, in `single_device_links`.
- **Even division over PoPs**: `split_over_pops: even` in `sizing` divides the
  traffic of a city equally over its PoPs with equally long routes between cities,
  and then over the links of each PoP.
  It accepts a model with a controller, meshes or any other routing. The record of
  the step has the division used in `assumptions`.
- **More capacity on chosen links**: the step `augment` multiplies the capacity of
  links between `sizing` and `wiring`. Its record lists each raised link with its
  capacity before and after. See
  [raise the capacity of chosen links](docs/recipes.md#raise-the-capacity-of-chosen-links).
- **Traffic of a pair of data centres**: `traffic` with `pair_sets: true` writes a set
  of demands for each pair, so a rule on `<matrix>/*` gives one uncertain `scale` to
  all traffic of the pair. See
  [generate or replay traffic](docs/recipes.md#generate-or-replay-traffic).
- **One equipment table for several designs**: with `unused_names: allow`, `equipment`
  and `ports` ignore roles, pairs and platforms that a variant of a study does not
  have. The record of the step lists them in `unused_names`. See
  [one table for several designs](docs/recipes.md#one-table-for-several-designs).
- **Optics inside sites**: `fabric_optics` in `equipment` replaces the optics of a
  site design by role pair, counts them for the capacity of the links and checks
  the ports. See [optics inside a site](docs/recipes.md#optics-inside-a-site).
- **Health and campaigns**: `add` accepts the sections `health` and `campaigns`.
- **Recipes in Python**: `builtin_steps()` returns the built-in steps. `run` can
  continue a recipe from its earlier records with `prefix` and hand each intermediate
  state to a `checkpoint` function. `check_recipe` and `check_records` check a recipe or
  its records without running it, and `Step.option_names()` lists the options of a step.
  See [model recipes](docs/recipes.md#model-recipes).

## [0.10.1] - 2026-12-23

### Added

- `wiring` accepts `wire_capacity` to set the usable capacity of each duplex
  wire and balance the wires across edge devices and groups.
- Recipe runs check model assembly without calling steps twice.

### Changed

- **Installation**. Require `netlab-model>=0.4.1,<0.5`.

## [0.10.0] - 2026-12-23

### Added

- **Census geography**. Record WGS 84 latitude and longitude on road forks
  and on the bends a map needs. Every other junction is within 500 m of the
  place that its share of the road length gives between them. Each metro has
  its Census area name in `attrs.name`. An area name with a dollar sign is
  refused, because a model would read a variable there.
- `add` inserts model declarations inline or from a captured file at any recipe step.

### Fixed

- Preserve the original declaration location when resuming before an `add` step.

- **Length units**. Use resolved length units for geography imports,
  Census generation, site-link metrics and gravity and hose distances.
- **Geography**. Preserve measured Census lengths when joining road pieces
  and converting units. Validate the minimum of two metros before GIS
  processing. Require matching time units when a map declares physical
  delays or timers, and identify the map file when replacing geography
  causes a Model refusal.

### Changed

- **Installation**. Require `netlab-model>=0.4.0,<0.5`.

- **Recipe execution**. NetLab batches can resume a checked step prefix with its full trace.

- **Model documents**. Trace input and output digests and CLI model output use compact JSON.

- **BREAKING — Traffic replay**. `traffic(file=...)` requires literal demands
  and matching resolved rate units, plus matching resolved length units when
  demands carry `attrs.euclidean_distance`. Materialize matrices that use
  variable references, blueprints or `expand` before replay.
- **Docs**. Extend the [shared-duct example](docs/shared-duct.md) with a
  follow-up question about offered traffic on the prepared separated design.

## [0.9.0] - 2026-12-13

**BREAKING** NetLab-TopoGen generates NetLab-Model documents. Build a network
with [Python recipes](docs/recipes.md#model-recipes). The command line generates
the geography that a recipe can read.

### Changed

- **BREAKING — Command**. `netlab-topogen generate` takes `--uac-polygons`,
  `--tiger-roads` and `--conus-boundary` for the Census ZIP files. Use
  `--settings FILE` for optional geography settings. The required `-o FILE`
  names a YAML model file. Output directories, graph JSON and image previews
  are no longer supported.
- **BREAKING — Dependencies**. TopoGen requires `netlab-model>=0.3.0,<0.4`
  and NumPy. Install `netlab-topogen[geography]` to generate Census geography
  or gravity and hose traffic. Reading saved geography needs only the base
  package. TopoGen no longer installs NetGraph, Matplotlib or Contextily.
- **BREAKING — Length units**. Use `snap_precision`, `max_edge`,
  `max_corridor_distance`, `max_metro_highway_distance` and `max_uac_radius`
  without the old unit suffixes. They use `units.length`, as do carrier
  lengths and metro radii. The default grid spacing is 0.01 km or 10 m.
- **BREAKING — Corridors**. Metros attach to the connected road network with
  the most road length. Ties for the nearest vertex and shared metro anchors
  are refused. Distance limits apply only to proposed nearest neighbours
  and default to no limit. TopoGen adds pairs in road-distance order until
  all metros are connected and, with at least three metros, removing any
  one corridor leaves them connected. A shared segment can still take down
  several corridors.
- **BREAKING — Traffic**. Supply `dc_power` in watts and `rate_per_power`
  in model rate units per watt. Use `matrix` to name a demand set.
  `rounding` uses the rate unit. `min_distance` and `attrs.euclidean_distance`
  use the length unit. Gravity and hose can exclude same-metro pairs.
  Hose refuses infeasible margins.
- **BREAKING — Ports**. Set per-unit limits with component `attrs.ports`
  and `attrs.slots`. Declare line-card layouts in `ports_per_card`. There
  is no implicit 16-slot router or 32-port card layout.

### Added

- **Recipes**. `netlab_topogen.run` passes a validated model between named
  steps and returns the final model and a build record. Reuse a model with
  `start=`. An error in a step identifies its entry with `RecipePosition`.
- **Build records**. Each entry includes SHA-256 digests of the written
  input and output models and any input files. The final entry reports
  `failure_pools`, including total highway segment length. A missing segment
  length is reported at that entry.
- **Geography**. `geography_from_census` generates reusable geography.
  `geography` reads it and checks the length unit. Access fibres contribute
  to corridor length. Highway cuts can select segments alone and use
  `attrs.metros` to exclude carriers with an endpoint inside a metro circle.
- **Sites**. `sites` creates PoPs and data centres at named metro places.
  Each site has its own physical location. `site_links` connects them with
  local cables along ring arcs and inter-metro links over corridors. Metrics
  round carrier lengths in kilometres up to an integer, with a minimum of 1.
- **Traffic**. `traffic` generates uniform, gravity or hose demands in DC
  address order, or restores demands from a saved model.
- **Sizing**. `sizing` provisions site links from directed traffic before
  wiring. Without an explicit quantum, it rounds fractional requirements
  up to a whole model rate unit.
- **Wiring**. `wiring` applies site blueprints and pairs their edge devices.
  The packaged designs are `single_router`, `clos_l16_s4`, `dragonfly_a3_h2_g7`,
  `dragonfly_custom_g4` and `dc_region`. Each site link holds its wires.
  `split_capacity` divides each direction's budget into whole units, assigns
  the remainder in wire-name order and refuses fractional budgets.
- **Equipment**. `equipment` assigns platforms by device role and fits optics
  at both ends of each site wire. Fabric optics stay unchanged.
- **Ports**. `ports` creates city and corridor port circuits and fills line
  cards in wire-name order. It refuses rules matching on `via` or `via.*`
  that reach a rewritten wire before or after its carrier changes.

### Removed

- **BREAKING — Scenarios**. The NetGraph scenario generator, its configuration
  file, `build.sh`, `netlab-topogen info` and `netlab-topogen build` are gone.
- **BREAKING — Geography**. Remove `min_edge_length_km`, `filter_largest_component`,
  `require_connected`, `min_largest_component_fraction` and `risk_groups`
  from settings. Short road edges are retained when their snapped ends differ.
- **BREAKING — Python API**. Removed `TopologyConfig`, `RunContext`,
  `build_integrated_graph`, `save_to_json`, `load_from_json`,
  `assign_risk_groups` and `extract_corridor_graph`. Import recipe steps
  directly from `netlab_topogen`.
- **BREAKING — Modules**. Removed `netlab_topogen.scenario`, `.validation`,
  `.context`, `.visualization`, `.blueprint_viz`, `.library`, `.blueprints_lib`,
  `.components_lib`, `.failure_policies_lib`, `.workflows_lib` and `.log_config`.
  The configuration, corridor, graph, geography, naming, numerical and role
  helpers are internal.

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

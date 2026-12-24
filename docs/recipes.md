# Python recipes

Use the [runner and custom steps](#model-recipes) to turn
[geography](geography.md#read-a-geography-file) into a model for analysis.
[Generate and connect sites](#generate-sites),
[add demands and size links](#generate-or-replay-traffic),
[raise the capacity of chosen links](#raise-the-capacity-of-chosen-links), or
[wire and equip sites](#wire-a-sized-site-network).

## Add model declarations

Use `add` after the records it refers to exist. For example, put your own
demands between site generation and sizing. Each step validates the combined
model. Names must be new within their section (nodes and links are separate).
Rules append in order. A duplicate reports the old and new declaration paths,
including declarations from files in a shared recipe prefix.

```python
from netlab_model import build_model
from netlab_topogen import add, run

start = build_model({"network": {"nodes": {"A": {}, "B": {}}}})
model, trace = run(
    [{"add": {"demands": {"d": {"source": "A", "destination": "B", "rate": 2}}}}],
    steps={"add": add},
    start=start,
)
```

Use `{"add": {"file": "demands.yaml"}}` to read the sections from a file.
The file can refer to the current model. The step records its input digest.
Supply either the file or inline sections in each call.

## Model recipes

A recipe is an ordered list of named calls. Supply the step definitions with
`steps=`. Each function receives the previous step's validated NetLab-Model
`Model` as its first positional argument and the step parameters as keyword
arguments. It returns a validated `Model`. To change the model, edit the
plain maps, lists and scalars returned by `model_document(model)` and pass
the result to `build_model`. Build once per step. A step that changes
nothing can return its input. Declare the model parameter positional-only
(`def step(model, /, *, ...)`) if a recipe parameter could share its name.
Non-file parameters use plain JSON values. A finite `numpy.float64` is passed
as a Python `float`. Convert `numpy.int64` to Python `int` before passing it.

`builtin_steps()` returns a new dictionary of all built-in steps. Add your own
definitions to that dictionary to use both sets in one recipe.

```python
from netlab_model import build_model, model_document
from netlab_topogen import Step, run


def seed_place(model, /, *, place):
    return build_model({**model_document(model), "physical": {place: {}}})


model, record = run(
    [{"seed_place": {"place": "A"}}],
    steps={"seed_place": Step(seed_place, writes=("physical",))},
)
assert model_document(model) == {"physical": {"A": {}}}
assert record[0]["name"] == "seed_place"
```

In a step definition, `reads` lists the sections the function requires and
`writes` lists the sections it may add, replace or remove. Use dotted names
such as `network.nodes` to name a subsection without granting writes to its
siblings. `run` checks the written declarations of each changed model against
the previous model. Two spellings that produce identical written declarations
count as the same value. Steps are trusted Python code, and the write check
guards against accidental edits outside their declared sections.
A missing required section, an undeclared write, a result of the wrong type
or a model refusal stops the recipe. A refusal of a built-in or external
step's result keeps the source locations reported by NetLab-Model.
An exception from a recipe entry keeps its type and has a
`recipe_position` attribute of type `RecipePosition`. Its `index` is
zero-based and its `name` holds the step name when the entry supplies one.
For example, the note `recipe[1]['sites']` identifies the second entry.

`run` checks the form of all entries before it calls the first step: each maps
the name of one step definition to its parameters. `check_recipe(recipe, steps)`
makes only this check. Each step checks its own parameters when it runs. The
recipe may be a generator. `run` reads it to the end first and keeps the parameters
as they were when each entry came.

TopoGen leaves the model's bandwidth resolution unchanged. Choose a fixed
`units.resolution` small enough to represent the smallest positive capacity
the solver will see, including the capacity left after a circuit cut.

Use `files=("file",)` in a step definition when the recipe parameter `file`
names an input file. A custom step receives the file bytes in place of the path.
Each build record entry gives the step's `name`, its non-file `parameters`
as plain JSON data, and `input_digests` keyed by file parameter name. File
digests cover the bytes passed to the step, not the paths. The
`input_digest` and `output_digest` identify the models before and after
the step by their written documents. Both cover the UTF-8 bytes from NetLab-Model's
`write_model(model, compact=True)`. All digests are SHA-256 with a `sha256:` prefix.

The runner opens a NetLab-Model `build_session()` for each recipe. It reuses compact
text for unchanged sections. By default Model checks every 32nd assembly per worker.
Set `NETLAB_CHECK_EVERY_BUILD=1` to check every assembly, as in this project’s CI.
A mismatch stops the run. The check never calls a step twice.

When NetLab resumes matching recipe steps within a batch, each row's trace
includes the recorded input and output digests of the shared steps.

NetLab-Model reads saved geography and traffic directly from those captured
bytes and reports refusals under the original filename.

The digest covers key order. Build every map in a fixed order, never by
iterating over a set.

`run` returns the final model and a list of `StepRecord` values. Without `start=` the recipe
starts from an empty model. Pass a `Model` as `start=` to run a suffix of the
recipe: the model a previous run returned, or one you built with
`build_model` or read with `read_model` (which report refusals at their input
locations). Several recipes can share a prefix by starting from the same
returned model. Each run leaves its input model intact. The record describes only the
steps actually run. When continuing from a returned model or from its output
saved with `write_model(model, compact=True)`, the first `input_digest` matches the previous run's
last `output_digest`.

Pass `prefix=` with the records that produced `start=` to keep the original
step indices and return the combined record. Each record must have the fields
above and start with the digest at which the one before it ended. The digest of
`start=` must match the last `output_digest` in the prefix, even when the
remaining recipe is empty. `check_records(records, model_digest=...)` makes the
same checks on stored records. Pass an `Origins(start_model)`
tracker to the first run and its `copy()` to each continuation to retain the
locations of declarations from earlier steps. A `checkpoint(model, record)`
callback sees the current model and the live record after each new step,
before the final failure pools are added. Copy the record entries and the
tracker in the callback to save a checkpoint for a later continuation.

The final step's record entry includes `failure_pools`. TopoGen calls
NetLab-Model's `failure_pool` on the finished model without adding failure
sets or changing what existing rules and questions can see. Device and
fabric-link counts omit holders. An empty recipe has no record entries.

| Key | What it measures |
|---|---|
| `segment` | Highway segments, not corridors or access fibres |
| `segment_length` | Total length of those segments in the model's length unit |
| `metro_cable` | Physical carriers tagged `metro_cable` |
| `port` | Physical carriers tagged `port`. The built-in `ports` step tags corridor ports separately as `lh_port`. |
| `device` | Devices tagged `core`, `leaf` or `spine` |
| `card` | Line cards, including cards that serve corridor ports |
| `fabric` | Forwarding links tagged `fabric` |

Empty pools have a count of zero. Segment lengths are summed as written
decimals before conversion to a record number. A selected segment without
a length stops the run. The `ValueError` names the segment. Its
`recipe_position` and note identify the final recipe entry, where TopoGen
computes the pools.

## Generate sites

The `sites` recipe step makes a group of site nodes for each named physical
place tagged `attrs.kind: metro`. Tag an isolated metro the same way. Leave
highway junctions untagged. A carrier is not a metro even if it has the tag.
A metro may be nested under named places, as in `UK/London`. No part of its
address may be indexed, and one metro may not be inside another.

Set `pops` to the nonnegative integer number of points of presence (PoPs)
per metro. List the full place addresses of metros that get a data centre
once each in `dc_at`, or pass an empty list. The step refuses a geography with no
metro places and a `dc_at` address that is not a metro. It replaces
`network.nodes` and adds a physical place for every site. Network groups
mirror the nesting of the metro's place. A site has the same address as
its physical place, uses that place as its `location`, and has an
`attrs.role` of `pop` or `dc`. The step does not create links.

You can start with the result of `geography` or build a model directly.

```python
from netlab_model import build_model, select
from netlab_topogen import run, sites

model, _ = run(
    [{"sites": {"pops": 1, "dc_at": ["A"]}}],
    steps={"sites": sites},
    start=build_model(
        {"physical": {"A": {"attrs.kind": "metro"}, "B": {"attrs.kind": "metro"}}}
    ),
)
dcs = select(model, {"nodes": "**", "match": {"attrs.role": "dc"}})
assert model.nodes.address(dcs.rows) == ["A/dc"]
```

## Connect sites

Run `site_links` after `sites`. Supply a positive symmetric capacity in the model's
rate unit for each link kind. The step connects every pair of PoPs within
a metro (`intra_metro`) and each data centre to every PoP in its metro
(`dc_to_pop`). On each corridor, it pairs the PoPs at its two ends in model
address order (`inter_metro_corridor`). An unmatched PoP gets no link on
that corridor. Every generated link carries its kind in `attrs.kind`.

Each local link runs over its own physical cable tagged
`attrs.kind: metro_cable`, with ends at the two sites' own places. PoPs
are evenly spaced in address order on a ring. Their cables take the shorter
arc. The DC generated by `sites` sits at the first PoP on the ring. Its cable
to that PoP has zero length, and its cables to the others take the shorter
arc. A metro with more than one PoP needs a finite positive `attrs.radius`
in the model's length unit.

Each inter-metro link uses its corridor as `via`, including its access
fibres. Every link's metric is its carrier's effective length in kilometres,
rounded up with a minimum of 1. The cable or corridor keeps its unrounded
physical length. Link and cable names identify their endpoints. A corridor
link name also identifies its corridor, so parallel links have distinct
names and adding unrelated sites leaves existing names unchanged.

```python
from netlab_model import build_model
from netlab_topogen import run, site_links, sites

model, _ = run(
    [
        {"sites": {"pops": 1, "dc_at": []}},
        {"site_links": {"intra_metro": 1600, "dc_to_pop": 1600, "inter_metro_corridor": 800}},
    ],
    steps={"sites": sites, "site_links": site_links},
    start=build_model({
        "physical": {
            "A": {"attrs.kind": "metro"},
            "B": {"attrs.kind": "metro"},
            "X": {},
            "access": {"ends": ["A", "X"], "length": 0.125, "attrs.kind": "access"},
            "highway": {"ends": ["X", "B"], "length": 30, "attrs.kind": "segment"},
            "ab": {"segments": ["access", "highway"]},
        }
    }),
)
assert model.physical.effective("length").value.decode(model.physical.rows(["ab"])) == [30.125]
assert model.links.effective("metric").value.decode(range(len(model.links))) == [31]
```

## Generate or replay traffic

The `traffic` step requires `physical` and `network.nodes` and replaces only
`demands`. It reads data-centre nodes tagged `attrs.role: dc`.
Pass `dc_power` as a map from full DC node addresses
to power in watts. The map must contain every DC and no other nodes. Set
`rate_per_power` to the offered traffic in the model's rate unit per watt and give the step an
integer `seed`. The generator visits DCs in model address order, independent of
the order in which the geography discovered them. Rates are written in the
model's rate unit.

The recipe reads its numeric parameters as written decimals. Projection,
irrational roots and powers, random draws and the
iterative hose fit can use floating point. Each numerical result is taken
at its exact binary value before further arithmetic. Rational roots and
powers, products and divisions are exact, as are normalization,
offers, priority shares, scaling and quantization. Rates are converted to
the model's numeric representation only when written.

Uniform divides the offered rate equally over ordered pairs of distinct
DCs. Gravity weights pairs by power and distance. Hose fits each DC's
outbound and inbound totals to its power times `rate_per_power`, then averages
the two directions of each pair. A positive hose margin larger than all the
others combined is infeasible. With same-metro pairs excluded, the combined
margin of a metro cannot exceed the combined margin of the other metros.
Forwarding policy belongs
to the study and is not set by this step.

Gravity and hose take each DC's centre from the nearest place tagged
`attrs.kind: metro` that contains its location. The location itself can
be the metro. Install the `geography` extra for these models. They project
the metro's `attrs.lat` and `attrs.lon` into metres using the Census
defaults of `EPSG:5070` and one decimal place. If the Census recipe used
different settings, pass the same `target_crs` and `coordinate_precision`
to traffic. After rounding the projected coordinates, the generator measures
their straight-line distance and clamps it to `min_distance` in the
model's length unit (default 1 km or 1,000 m). The output attribute
`attrs.euclidean_distance` rounds the effective distance up to a whole model
length unit.

Set `matrix` to name the demand set. It holds the demands `pair-1`, `pair-2` and
so on, one for each direction and priority. With `pair_sets: true` each of these
is a set instead, with all traffic of one pair of DCs, such as `there-p0` and
`back-p0`. A rule on the sets then treats a pair as a whole. This one draws one
growth factor for each pair:

```yaml
rules:
  - demands: default/*
    set: {scale: {mean: 1, distribution: lognormal, sigma: 0.3}}
```

`priority_ratios` maps decimal
string keys such as `"0"` and `"2"` to nonnegative shares that sum to one.
Use no leading zeros. Without `priority_ratios`, all traffic has priority zero.
Gravity takes `alpha`, `beta`, `min_distance`,
`exclude_same_metro`, `max_partners_per_dc` and `jitter_stddev` in
`gravity`. Hose takes `tilt_exponent`, `beta`, `min_distance`,
`exclude_same_metro` and `carve_top_k` in `hose`. In either generator
`exclude_same_metro: true` forbids pairs within a metro. Use `samples`
to generate multiple hose matrices, named `<matrix>_1`, `<matrix>_2` and so on.

For gravity or hose, set `rounding` to a positive increment in the model's
rate unit. For each priority, the generator rounds each pair's combined
rate using `rounding_policy` (`nearest`, `ceil` or `floor`). If the rounded sum
falls short, it rounds the shortfall to the nearest number of increments
and gives one each to the pairs with the largest deficits. It never removes
an excess. The two directions split the final pair rate equally. With
`rounding` omitted or zero, the generator skips this step.

Save a complete generated model with `write_model` to freeze its matrix.
Use `traffic` with only `file` to copy the saved `demands` into another model
with matching endpoint addresses and the same resolved rate unit
(default `Gb/s`). If the saved demands carry `attrs.euclidean_distance`,
the resolved length units must also match (default `km`). If the demands
use variable references, blueprints or `expand`, materialize the matrix first.
The recipient model's rules apply to the copied demands.

```python
from pathlib import Path

from netlab_model import build_model, model_document, write_model
from netlab_topogen import run, sites, traffic

start, _ = run(
    [{"sites": {"pops": 1, "dc_at": ["A", "B", "C"]}}],
    steps={"sites": sites},
    start=build_model(
        {"physical": {name: {"attrs.kind": "metro"} for name in ("A", "B", "C")}}
    ),
)
model, _ = run(
    [{"traffic": {
        "model": "uniform",
        "seed": 11,
        "dc_power": {"A/dc": 100_000_000, "B/dc": 200_000_000, "C/dc": 300_000_000},
        "rate_per_power": 0.000001,
    }}],
    steps={"traffic": traffic},
    start=start,
)
demands = model_document(model)["demands"]
rows = demands["default"]["demands"].values()
assert len(rows) == 6 and all(row["rate"] == 100 for row in rows)
matrix = Path("matrix.yaml")
matrix.write_text(write_model(model), encoding="utf-8")
restored, _ = run(
    [{"traffic": {"file": matrix}}], steps={"traffic": traffic}, start=start
)
assert model_document(restored)["demands"] == demands
```

## Size site links from traffic

Run `sizing` after `site_links` and `traffic`, before adding site blueprints
or wiring. It reads a demand set named by `matrix` (default `default`). Each
demand must resolve to one site at each end. The matrix must contain at
least one demand and the model must have an inter-metro corridor link.
The step sizes the three kinds of site link generated by `site_links`, with one named link per declaration
under top-level `network.links`. It refuses counted links, links declared
inside a node and declarations that resolve to multiple site links. Holders,
their wires and unrelated links stay unchanged. A plain link between sites
must carry a supported `attrs.kind`. The resulting site budgets
can be reused across site designs.

Traffic between metros follows the shortest routes on the corridor graph.
Sizing uses that graph, independent of solver forwarding policies or demand
path exclusions.
Each corridor must have one positive integer metric shared by both directions.
At each metro traffic splits equally among the individual outgoing links on
shortest routes, including parallel links.
Each corridor's budget covers the larger of its two directed loads times
`headroom` (default 1.3, minimum 1), rounded up by `quantum`. A corridor
with no load keeps its capacity. A positive demand between disconnected metros is refused.
Demand rates, demand scales and kept capacities use the model's exact
values. Recipe factors and the quantum use their written decimal values.

A DC–PoP link uses `dc_to_pop_factor` (default 1.2) times the sum of sized corridor
capacities at its PoP. An intra-metro link uses `intra_metro_factor`
(default 0.8) times the smaller of its two PoPs' sums. Those requirements round
up by the same quantum. `keep_base` preserves existing capacities as minimums after
rounding and is on by default. A kept base must be a whole number of model
units, including on idle corridors, which always keep their base. Sizing
refuses fractional kept bases by link name.

`quantum` is in the model's rate unit. If omitted or set to zero, the step
rounds up to a whole unit of that model rate. An explicit quantum must also
leave a whole final budget on each link so that wiring can split it into whole units.

```python
from netlab_model import build_model, model_document
from netlab_topogen import run, sizing

start = {
    "physical": {"A": {"attrs.kind": "metro"}, "B": {"attrs.kind": "metro"}},
    "network": {
        "nodes": {
            "A": {"location": "A", "attrs.role": "pop"},
            "B": {"location": "B", "attrs.role": "pop"},
        },
        "links": {
            "ab": {
                "ends": ["A", "B"],
                "metric": 1,
                "capacity": 3200,
                "attrs.kind": "inter_metro_corridor",
            }
        },
    },
    "demands": {
        "default": {
            "demands": {
                "out": {"source": "A", "destination": "B", "rate": 2500},
                "back": {"source": "B", "destination": "A", "rate": 1000},
            }
        }
    },
}

sized, _ = run(
    [{"sizing": {"headroom": 1.3, "quantum": 3200}}],
    steps={"sizing": sizing},
    start=build_model(start),
)
assert model_document(sized)["network"]["links"]["ab"]["capacity"] == 6400
```

## Raise the capacity of chosen links

Use `augment` after `sizing` and before `wiring` to make a corridor wider than
the budget that `sizing` computed. Each entry of `links` selects links with
`match`, as a model rule does, and multiplies the capacity of each selected
link by `factor`, a number above 1. The links keep their ends, metric and
carrier. The later steps add the wires, optics and ports for the new capacity.
An empty list changes nothing, so a study can switch the change on by variant.

```python
from netlab_model import build_model, model_document
from netlab_topogen import augment, run

sized = build_model({
    "physical": {
        "A": {"attrs.kind": "metro"},
        "B": {"attrs.kind": "metro"},
        "road": {"ends": ["A", "B"], "length": 30},
    },
    "network": {
        "nodes": {
            "A": {"location": "A", "attrs.role": "pop"},
            "B": {"location": "B", "attrs.role": "pop"},
        },
        "links": {
            "ab": {
                "ends": ["A", "B"],
                "capacity": 6400,
                "metric": 30,
                "via": "road",
                "attrs.kind": "inter_metro_corridor",
            }
        },
    },
})
wider, record = run(
    [{"augment": {"links": [{"match": {"ends": ["A", "B"]}, "factor": 2}]}}],
    steps={"augment": augment},
    start=sized,
)
assert model_document(wider)["network"]["links"]["ab"]["capacity"] == 12800
assert record[0]["augmented_links"] == {"ab": {"before": 6400, "after": 12800}}
```

The step's record lists every raised link in `augmented_links`, with its
capacity `before` and `after`. Read it to see what a selection reached: two
cities can have links over several routes. Add `via` to `match` to choose one
route.

The factor applies to the capacity in the model that the step receives. A
recipe that runs again starts from the sized budget. The step refuses

- an entry that selects no link
- a factor of 1 or less
- a result that is not a whole number of model units
- a link that an earlier entry or an earlier `augment` step of the recipe raised
- a link with zero capacity, or with a capacity that a rule supplies
- a counted link, a link declared inside a node, or a link that is already wired

Only the selected links change. `sizing` does not run again, so the links
inside a city keep their capacity. Select them in an entry of their own if they
must grow too.

To put another link on the same route, use `add` after `sizing` and repeat the
metric, carrier and kind of the first link.

```python
from netlab_topogen import add

parallel, _ = run(
    [{"add": {"network": {"links": {"ab-2": {
        "ends": ["A", "B"],
        "capacity": 6400,
        "metric": 30,
        "via": "road",
        "attrs.kind": "inter_metro_corridor",
    }}}}}],
    steps={"add": add},
    start=sized,
)
```

If you add it before `sizing`, the two links share the traffic, and each gets a
smaller budget. A link without `via` has no route, so no cut of a road takes it
down. The `ports` step refuses such a link. Without that step the model accepts
it.

## Wire a sized site network

Run `wiring` on a model with plain site links and site-link budgets,
such as the output of `sizing`. Supply `pop` with a [site blueprint](#site-blueprints)
name. It defaults to `single_router`. Omit `at` to apply the design to every PoP.
Pass a list of metro names in `at` to use the design only there and leave
other PoPs on `single_router`. A blueprint already defined in the model
can also serve as the PoP design. The output includes the site library.

Wiring keeps each site link as a holder of the same name and endpoints.
Each wire keeps the link kind, metric and physical carrier, including
counts on named circuits. Devices with effective `attrs.edge: true` can
terminate these wires. Site locations and edge marks include inherited
values and model rules. A DC site such as `A/dc` has one device at
`A/dc/dc/dc`.

By default, the step pairs devices in model address order. If one side
has fewer devices, it repeats equally often. The step refuses a link whose
sides cannot pair this way. It [divides the budget into whole units](#split-a-wire-budget)
separately for each sending end and refuses fractional budgets.

Set `wire_capacity` to the usable capacity of one full-duplex wire in the
model's rate unit. This value must be finite and positive. Both directions
must have the same positive budget, exactly divisible by the wire capacity
in decimal arithmetic. For example, 3,200 Gb/s at 800 Gb/s gives four
wires, regardless of the device counts.
An empty bundle cannot represent a site link. The step refuses zero,
unequal or indivisible budgets with the link name and budget.

Each site cycles through its edge devices across all incident links.
A group consists of devices with the same immediate parent. Higher
levels of the hierarchy do not affect grouping. Wiring takes one device
per group in model address order, then the second device of each group
that has one, and so on. With equal groups
each link visits every group before repeating one. Each link uses as many
distinct devices as its line count allows. Total external line counts at
one site differ by at most one per device. The step orders site pairs by
node declaration order and breaks ties by kind, budget, directional metric,
carrier and finally link name. Reordering link declarations has no effect.

A demand end written directly as a DC site address, a one-address list or
`{nodes: address}` follows the DC device. The step preserves the form, rate
and priority. An end that selects a DC site through a filter, condition,
label, template or parameter is refused before wiring. Use a direct site
address before wiring, or add that demand afterwards using the DC device's
address.

```python
from netlab_model import build_model, model_document
from netlab_topogen import run, wiring

sized = {
    "network": {
        "nodes": {site: {"attrs.role": "pop"} for site in ("west", "east")},
        "links": {
            "ab": {
                "ends": ["west", "east"],
                "capacity": 3200,
                "attrs.kind": "inter_metro_corridor",
            }
        },
    },
}
model, _ = run(
    [{"wiring": {"pop": "clos_l16_s4"}}],
    steps={"wiring": wiring},
    start=build_model(sized),
)
links = model.links
capacity = links.effective("capacity").value
assert capacity.decode(links.rows(["ab"])) == [3200]
wires = model_document(model)["network"]["links"]["ab"]["links"]
assert capacity.decode(links.rows([f"ab/{name}" for name in wires])) == [200] * 16

fixed, _ = run(
    [{"wiring": {"pop": "clos_l16_s4", "wire_capacity": 800}}],
    steps={"wiring": wiring},
    start=build_model(sized),
)
bundle = model_document(fixed)["network"]["links"]["ab"]["links"]
assert [wire["capacity"] for wire in bundle.values()] == [800] * 4
```

## Equip a wired network

Run `equipment` after wiring to add platforms to devices and optics to the
ends of wires between sites. The components must already be in the model's
`components` section. Use `platforms` to map a device's effective `attrs.role`
to a platform component. Each matching leaf device gets one platform. Devices
with no mapping are unchanged. Every role in the map must match a leaf device.

Use `optics` to map `local_role->remote_role` to the optic at the local end.
Every role pair in the map must occur on a site wire. With a nonempty map,
every positive-capacity site wire needs an assignment at both ends.
An optic's `attrs.capacity` must be positive and
in the model's rate unit.

Each end gets the smallest whole count that covers the wire's capacity
using that end's optic. For a full-duplex wire with different capacities
by direction, both ends must cover the larger direction. The calculation
uses the written decimal values for wire and optic capacities. At 800 Gb/s
per optic, a 1601 Gb/s wire needs three optics at each end. A wire with
zero capacity in both directions gets no optics and adds no optic cost.
After the model resolves all rules, the step refuses a zero-capacity wire
if an end has explicit optics or an installed platform supplies its default
optic. The refusal names the wire and the conflicting end.
The step leaves wire capacities and fabric optics unchanged.

```python
from netlab_model import build_model, model_cost
from netlab_topogen import equipment, run, wiring

sized = {
    "components": {
        "Router": {"capex": 100, "power": 10, "power_max": 12},
        "ZR": {"attrs.capacity": 800, "capex": 5, "power": 2, "power_max": 3},
    },
    "network": {
        "nodes": {site: {"attrs.role": "pop"} for site in ("west", "east")},
        "links": {
            "ab": {
                "ends": ["west", "east"],
                "capacity": 1601,
                "attrs.kind": "inter_metro_corridor",
            },
        },
    },
}
model, _ = run(
    [
        {"wiring": {}},
        {"equipment": {"platforms": {"core": "Router"}, "optics": {"core->core": "ZR"}}},
    ],
    steps={"wiring": wiring, "equipment": equipment},
    start=build_model(sized),
)
cost = model_cost(model)
assert cost.capex == 230
assert cost.power == 32
```

## Place ports and line cards

Run `ports` after `equipment`, or use it with `start=` on an equipped
model. An isolated zero-capacity wire keeps its carrier and receives no
ports. A wire with capacity needs a `via`. When the step rewrites a carrier, the wire's single `via` must be
written on a link under `network.links` or supplied by a top-level link
rule, not inside a node or blueprint. The device's location must be the
carrier's endpoint or a place inside it. If the carrier ends in a finer
place than the device's location, locate the device at that endpoint.
The step refuses link rules matching on `via` or `via.*` that reach a
rewritten wire either before or after its carrier changes.

In-city wires (`intra_metro` and `dc_to_pop`) need a metro cable
tagged `attrs.kind: metro_cable`. Corridor wires (`inter_metro_corridor`)
use their existing corridor. Fabric links are not changed.

Set `port_size` in the model's rate unit (default `800`). Port sizing uses
written decimals. Each wire takes
enough whole ports to carry its larger direction. For example, a wire with
capacity 1601 takes three ports at size 800. A zero-capacity wire takes none.
The wire runs over one circuit per port, and its capacity in each direction
is divided equally across the circuits. City port carriers are tagged
`port`, and corridor port carriers are tagged `lh_port`, so a city port
failure cannot draw a corridor port. The step preserves each wire's
resolved capacity and routing metric in both directions. It refuses a
rewrite that cannot keep those values.

Set `ports_per_card` to map platform component names to positive integer
card sizes. Use names of platforms installed on devices. The map defaults to empty. Platforms outside the map
have no line cards. Declare the socket limit with `attrs.ports` and
the card slot limit with `attrs.slots` on a platform component. Each
limit is a nonnegative whole count per installed unit. The socket budget
includes fabric optics. At each wire end, count the larger of the generated
port count and the sockets required by its optics. Each optic uses one socket
unless its component sets `attrs.ports`. For platforms
in the map, the slot count times the card size also bounds the socket
budget. The step checks the proposed equipment inventory before accepting
the rewrite. Ports fill cards in lexical wire-name order at each
device, so rearranging wire records does not change their card assignments.
A card is a place inside the device's location. Its ports end there, but
the device itself stays at its original location. Losing a card therefore
takes down its ports without taking down the device. A metro cable cut
takes down all its ports, and a highway segment cut takes down the ports
in every corridor over that segment.

## Site blueprints

A site blueprint describes the devices and fabric links inside a site. Choose
`single_router`, `clos_l16_s4`, `dragonfly_a3_h2_g7` or `dragonfly_custom_g4`
for a PoP, or use `dc_region` for a data centre. For example, save this as
`site.yml`.

```yaml
network:
  nodes:
    west:
      blueprint: clos_l16_s4
```

Load the packaged library with NetLab-Model.

```python
from importlib.resources import as_file, files

from netlab_model import read_model

library = files("netlab_topogen").joinpath("site_blueprints.yml")
with as_file(library) as path:
    model = read_model("site.yml", libraries=[path])
```

Each device has an `attrs.role`. Devices with `attrs.edge: true` can
terminate a wire to another site. Internal links carry `attrs.kind: fabric`.
The fabric links specify the optics at each end. The library does not assign
chassis or connect sites.

## Split a wire budget

Use `split_capacity(budget, wire_names)` to divide one direction's link budget
among its wires. Each wire gets the whole quotient. The first names in Python
string sort order get one additional unit each until the remainder is used.
The result maps names to integer capacities in that same order, and the shares
sum to the budget. For a bidirectional link, call the function with each
direction's budget separately.

```python
from netlab_topogen import split_capacity

assert split_capacity(11, ["w02", "w01"]) == {"w01": 6, "w02": 5}
```

Budgets accept `numbers.Rational` values (including NumPy integers and
`Fraction`), and floats, but not booleans. A budget must be finite, nonnegative
and whole. Floats use their exact binary value. A zero budget gives every
named wire zero capacity.

Pass an iterable of distinct, nonblank strings as wire names. A bare string
or bytes object raises `TypeError`. An invalid budget, an empty iterable or
an invalid or repeated name raises `ValueError`.

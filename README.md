# NetLab-TopoGen

[![CI](https://github.com/networmix/NetLab-TopoGen/actions/workflows/python-test.yml/badge.svg?branch=main)](https://github.com/networmix/NetLab-TopoGen/actions/workflows/python-test.yml)

NetLab-TopoGen runs Python recipes to produce validated NetLab models.

Build a network from a saved geography or generate geography from local US Census archives.

## Install

Use Python 3.11 or later. Run these commands in a terminal:

```bash
pip install netlab-topogen
```

The base package includes the recipe runner and NetLab-Model
(`netlab-model>=0.3.0,<0.4`). It does not install
an analysis engine. To generate from Census archives or run gravity and hose
traffic, install the `geography` extra.

```bash
pip install 'netlab-topogen[geography]'
```

Reading a saved geography needs only the base package. Call TopoGen from Python
with `netlab_topogen.run` when integrating it with other tools.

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
`write_model`. All digests are SHA-256 with a `sha256:` prefix.

NetLab-Model reads saved geography and traffic directly from those captured
bytes and reports refusals under the original filename.

The digest covers key order. Build every map in a fixed order, never by
iterating over a set.

`run` returns the final model and the record. Without `start=` the recipe
starts from an empty model. Pass a `Model` as `start=` to run a suffix of the
recipe: the model a previous run returned, or one you built with
`build_model` or read with `read_model` (which report refusals at their input
locations). Several recipes can share a prefix by starting from the same
returned model; TopoGen never changes a model. The record describes only the
steps actually run. When continuing from a returned model or from its output
saved with `write_model`, the first `input_digest` matches the previous run's
last `output_digest`.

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

### Split a wire budget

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

### Read a geography file

The `geography` step loads a NetLab-Model YAML document containing
`physical` and optionally `units`. It replaces only `physical` in the
recipe's model. The length units must agree. On either side, leaving out
`units.length` means kilometres (`km`). The step refuses a mismatch and
reports both units. A refusal identifies the input file.

Tag city places with `attrs.kind: metro`. Road junctions are places without
that tag. A corridor lists its chain of carriers under `segments`. Give each
carrier a `length`. Use `attrs.kind: segment` for highway segments and
`attrs.kind: access` for the fibre between a city point and its nearest road
point. Write a shared carrier once and reference it from each corridor that
uses it. NetLab-Model checks the chain and includes both kinds in the corridor
length. To draw highway cuts by length, select only `attrs.kind: segment`.

Save this example as `fork.geo.yaml`.

```yaml
physical:
  A: {attrs.kind: metro}
  X: {}
  B: {attrs.kind: metro}
  ax: {ends: [A, X], length: 3, attrs.kind: access}
  xb: {ends: [X, B], length: 30, attrs.kind: segment}
  ab: {ends: [A, B], segments: [ax, xb]}
```

```python
from netlab_topogen import geography, run

model, record = run(
    [{"geography": {"file": "fork.geo.yaml"}}],
    steps={"geography": geography},
)
physical = model.physical
assert physical.effective("length").value.decode(physical.rows(["ab"])) == [33]
```

### Generate geography from Census data

The `geography_from_census` step reads the three local [Census ZIP files](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/README.md#download-the-geographic-data)
and replaces `physical`. Distances, lengths and radii use `units.length`
from the recipe's model, which defaults to kilometres. The recipe record
identifies each input archive by its bytes.
When starting from an empty model, save the returned model with `write_model`
and reuse it with `geography`. If your model also has other sections, save
only `physical` and `units` for this step.
This example builds the corridor between Nashville and New Orleans.

```python
from pathlib import Path

from netlab_model import write_model
from netlab_topogen import geography_from_census, run

model, record = run(
    [{"census": {
        "uac_polygons": Path("data/tl_2020_us_uac20.zip"),
        "tiger_roads": Path("data/tl_2024_us_primaryroads.zip"),
        "conus_boundary": Path("data/cb_2024_us_state_500k.zip"),
        "settings": {
            "highway_processing": {"snap_precision": 0.01},
            "clustering": {
                "metro_clusters": 2,
                "override_metro_clusters": ["Nashville", "New Orleans"],
            },
        },
    }}],
    steps={"census": geography_from_census},
)
Path("census.geo.yaml").write_text(write_model(model), encoding="utf-8")
```

In [`settings`](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/netlab_topogen/schemas/geography_settings.json), use the geographic options in `projection`, `clustering`,
`highway_processing`, `corridors` and `validation`. Omit a setting to use
its default. For integer settings such as `k_paths`, use an integer such as
`1`. The recipe rejects `1.0` and booleans for those settings. Unknown settings
are refused. Set `clustering.metro_clusters` to at least 2. Each pattern in
`clustering.override_metro_clusters` selects the largest urban area whose
name matches the case-insensitive regular expression. The patterns must
select distinct areas. City names use the Census area name and code.
Each metro records its ring radius in `attrs.radius` in the model's length
unit. The site-links step uses it to give local cables their lengths.

Metro places record their centre once,
as `attrs.lat` and `attrs.lon` in WGS 84 degrees.
Roads and access fibres enter only the corridors that use them. A city
point already on a highway vertex needs no separate access carrier.

The step builds the corridor network in four stages.

1. **Roads.** It moves each road vertex to the nearest point of a grid with
   `highway_processing.snap_precision` model length units between points
   (default 0.01 km or 10 m)
   and measures each road edge as the straight line between two consecutive
   moved vertices. Vertices on the same grid point merge, which joins the
   roads that meet there. Of the connected pieces of this road network it
   keeps the one with the most road length, counting each edge once. If
   pieces tie, it keeps the one with the smallest vertex, comparing x and
   then y. For this choice, the order of pairs and the road limit below,
   each edge counts as a whole number of millimetres, rounded once. The
   sums are exact, so 100 m and 200 m of road equal 300 m. Each edge is
   rounded on its own, so a diagonal road divided into more edges can
   differ by up to half a millimetre per edge.
2. **Metros.** By default it takes the 30 urban areas with the most land
   (`clustering.metro_clusters`). The radius derived from each area's
   land area is capped by `clustering.max_uac_radius` (default 100 km or
   100,000 m) before rounding. Each metro gets a straight access fibre to
   the nearest vertex of the kept piece. A metro farther from it than
   `validation.max_metro_highway_distance` (default 10 km or 10,000 m) is
   refused. A tie between nearest vertices and two metros sharing an anchor
   are also refused.
3. **Pairs.** The road distance of two metros is the shortest road route
   between their access vertices. Each metro first proposes its
   `corridors.k_nearest` (default 3) nearest metros in a straight line.
   `corridors.max_edge` drops a proposed pair that is farther apart in a
   straight line, and `corridors.max_corridor_distance` one that is
   farther apart by road. The road limit rounds to the nearest millimetre
   and includes pairs exactly at the limit. Neither
   limit is set by default. The step then scans all pairs from the shortest
   road distance, with equal distances in the order of the two metro codes.
   It adds each pair whose metros are not yet connected, and each pair whose
   metros are separated by a cut corridor: a chosen pair that is the only
   link between two sides of the network. The limits do not apply to the
   scan.
4. **Routes.** Each pair gets up to `corridors.k_paths` available routes,
   one by default. It orders simple paths by the sum of their unrounded
   edge lengths, including access fibres. Each path becomes a corridor.

The result is one connected corridor network. With three or more metros it
stays connected when any one corridor is lost. Two metros select one pair.

Corridors may share road segments. Losing one segment takes down every
corridor that uses it, which can disconnect metros. The step makes no
claim that corridors are physically separate.

Inside a metro, many corridors run over the same few road pieces. On each
segment and access fibre, the step lists in `attrs.metros` every metro
whose circle holds either end of it. An end is in the circle when its
distance from the metro's centre, in the projected plane, is at most the
metro's `attrs.radius`. The list holds metro place names in name order. A
carrier in no circle has no `attrs.metros`. A metro listed for a carrier
applies to its whole length. If a carrier crosses another metro's circle
with both ends outside that circle, its list omits that metro.

To leave metro roads out of highway cuts, select the segments without
`attrs.metros`. To select the carriers in one metro, use `contains`.

```python
from netlab_model import build_model, select

model = build_model({"physical": {
    "A": {"attrs.kind": "metro"},
    "B": {"attrs.kind": "metro"},
    "X": {},
    "Y": {},
    "ax": {"ends": ["A", "X"], "length": 2, "attrs.kind": "access", "attrs.metros": ["A"]},
    "xy": {"ends": ["X", "Y"], "length": 40, "attrs.kind": "segment"},
    "yb": {"ends": ["Y", "B"], "length": 3, "attrs.kind": "segment", "attrs.metros": ["B"]},
    "ab": {"ends": ["A", "B"], "segments": ["ax", "xy", "yb"]},
}})
outside = {"physical": "**", "match": {"attrs.kind": "segment", "attrs.metros": {"exists": False}}}
in_b = {"physical": "**", "match": {"attrs.metros": {"contains": "B"}}}
assert model.physical.address(select(model, outside).rows) == ["xy"]
assert model.physical.address(select(model, in_b).rows) == ["yb"]
```

A coarser grid can merge road vertices and can also separate a previous
snap match. It also changes what is measured. The same road can become
longer or shorter, depending on where its vertices fall, and a metro can get
a different access vertex. If an area exceeds the access limit, check the
reported distance before increasing `validation.max_metro_highway_distance`.

### Generate sites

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

### Connect sites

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

### Generate or replay traffic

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

Set `matrix` to name the demand set. `priority_ratios` maps decimal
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
Use `traffic` with only `file` to copy its `demands` into another model
with matching endpoint addresses and the same rate unit. Neither the file's
topology nor its analysis settings are copied.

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

### Size site links from traffic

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

### Wire a sized site network

Run `wiring` on a model with plain site links and whole site-link budgets,
such as the output of `sizing`. Supply `pop` with a [site blueprint](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/README.md#site-blueprints)
name. It defaults to `single_router`. Omit `at` to apply the design to every PoP.
Pass a list of metro names in `at` to use the design only there and leave
other PoPs on `single_router`. A blueprint already defined in the model
can also serve as the PoP design. The output includes the site library.

Wiring keeps each site link as a holder of the same name and endpoints. The
wires pair devices whose effective `attrs.edge` is true in model address
order. Site locations and edge marks include inherited values and model
rules. If one side has more devices,
the smaller side repeats equally often. The step refuses a link whose sides
cannot pair this way. Every wire keeps the link kind, metric and physical
carrier.

Wiring [divides the budget into whole units](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/README.md#split-a-wire-budget)
separately for each sending end. The step refuses a fractional budget or a
direction whose wires do not sum to its budget. It never adjusts the budget
to fit a design. A DC site such as `A/dc` has one device at `A/dc/dc/dc`.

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
```

### Equip a wired network

Run `equipment` after wiring to add platforms to devices and optics to the
ends of wires between sites. The components must already be in the model's
`components` section. Use `platforms` to map a device's effective `attrs.role`
to a platform component. Each matching device gets one platform. Devices
with no mapping are unchanged.

Use `optics` to map `local_role->remote_role` to the optic at the local end.
With a nonempty optics map, every positive-capacity site wire needs an
assignment at both ends. An optic's `attrs.capacity` must be positive and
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

### Place ports and line cards

Run `ports` after `equipment`, or use it with `start=` on an equipped
model. An isolated zero-capacity wire keeps its carrier and receives no
ports. When the step rewrites a carrier, the wire's single `via` must be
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
card sizes. The map defaults to empty. Platforms outside the map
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

### Site blueprints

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

## Download the geographic data

Create a `data/` directory in your working directory and save these files there.
Keep the ZIP files as downloaded; do not unpack them.

- [Urban areas (2020)](https://www2.census.gov/geo/tiger/TIGER2020/UAC/tl_2020_us_uac20.zip)
- [Primary roads (2024)](https://www2.census.gov/geo/tiger/TIGER2024/PRIMARYROADS/tl_2024_us_primaryroads.zip)
- [State boundaries (2024)](https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_state_500k.zip)

To build the corridor between Nashville and New Orleans, save this as
`census-settings.yml`.

```yaml
clustering:
  metro_clusters: 2
  override_metro_clusters: [Nashville, New Orleans]
```

Run the command with that file.

```bash
netlab-topogen generate \
  --uac-polygons data/tl_2020_us_uac20.zip \
  --tiger-roads data/tl_2024_us_primaryroads.zip \
  --conus-boundary data/cb_2024_us_state_500k.zip \
  --settings census-settings.yml \
  -o census.geo.yaml
```

Pass `census.geo.yaml` to the [geography step](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/README.md#read-a-geography-file).
The settings file uses the same keys as the Python step. The command starts
with an empty model, so distances and radii are in kilometres. Without `--settings`,
the command uses the step's defaults. To generate Census geography as part of a recipe, use
[`geography_from_census`](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/README.md#generate-geography-from-census-data).

## Development

```bash
git clone https://github.com/networmix/NetLab-TopoGen
cd NetLab-TopoGen
python3 -m venv venv
source venv/bin/activate
python -m pip install -e '.[dev]'
make check-ci
```

This checks formatting, lint, types, geography settings, packaged site models and tests.
To include the national Census tests, set `TOPOGEN_CENSUS_DATA` to the directory
containing the three ZIP files and a `SHA256SUMS` file with one SHA-256 digest
and filename per line. Without it, those tests are skipped. The two solver
checks for wire and circuit capacities require NetGraph (`ngraph>=0.28.0,<0.29`).

In a Superset workspace, `bash .superset/workspace.sh setup` installs the
development environment; the Run button runs these checks.

[Changelog](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/CHANGELOG.md) · [MIT license](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/LICENSE)

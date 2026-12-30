# Python recipes

A recipe is an ordered list of steps that build a network model. This page
first explains how recipes run and how to write steps of your own. The
sections after that describe the built-in steps in the order in which a recipe
normally uses them:

| Step | What it does |
|---|---|
| [`geography`, `geography_from_census`](geography.md) | Read or generate the map of cities and physical routes |
| [`sites`](#generate-sites) | Place points of presence and data centres in the cities |
| [`site_links`](#connect-sites) | Connect the sites within and between cities |
| [`traffic`](#generate-or-replay-traffic) | Generate a demand matrix, or copy a saved one |
| [`sizing`](#size-site-links-from-traffic) | Set the capacity of the site links from the traffic |
| [`augment`](#raise-the-capacity-of-chosen-links) | Multiply the capacity of links that you choose |
| [`wiring`](#wire-a-sized-site-network) | Replace each site with devices and each site link with wires |
| [`equipment`](#equip-a-wired-network) | Assign platforms to devices and optics to wires |
| [`ports`](#place-ports-and-line-cards) | Give every wire its ports and line cards |
| [`add`](#add-model-declarations) | Insert declarations of your own, at any point |

## Model recipes

Each entry of a recipe maps the name of one step to its parameters, and
`steps=` tells `run` which step definition each name stands for.
`builtin_steps()` returns a new dictionary with all the built-in steps under
the names above. Add your own definitions to it to use both in one recipe.

A step is a function wrapped in `Step`. The function receives the NetLab-Model
`Model` that the previous step returned as its first positional argument and
the parameters of its entry as keyword arguments, and it returns a validated
`Model`:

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

To change a model, edit the plain maps, lists and scalars that
`model_document(model)` returns and pass the result to `build_model`, once per
step. A step that has nothing to change can return its input. Declare the
model parameter positional-only, as above, if a recipe parameter could have
the same name. The record of a run contains digests that depend on the order
of keys, so build every map in a fixed order and never by iterating over a
set.

In a step definition, `reads` lists the sections that the model must contain
before the step, and `writes` lists the sections that the step may add,
replace or remove. A dotted name such as `network.nodes` covers that
subsection without the ones beside it. After each step `run` compares the
written declarations of the new model with those of the previous one and
refuses a change outside `writes`. This check catches accidental edits. It is
no protection against hostile code, because steps are trusted Python.

Parameters must be plain JSON values, except for the paths of input files. A
finite `numpy.float64` is accepted and passed on as a Python `float`, but a
`numpy.int64` must be converted to `int` first. If a parameter is the path of
an input file, name it in the step definition, for example `files=("file",)`.
A recipe then gives the path as a string or a `pathlib.Path`, and the function
receives the bytes of the file in its place. The built-in steps that read a
model file parse the same bytes and report errors under the original file
name.

`run` checks the form of the whole recipe before it calls the first step: each
entry must map the name of one defined step to a map of parameters.
`check_recipe(recipe, steps)` makes this check alone. A recipe may be a
generator, which `run` reads to the end first, keeping the parameters as
they were when each entry came.

Parameters are checked when the step runs. If you misspell an option, the
error names the step and the unknown option and lists the options the step
accepts. To check names alone before binding values or reading files, call
`step.check_options(name, parameters)` with the registered step name.
`step.option_names()` returns the accepted names, or `None` if the step has
no fixed list. Custom steps that take `**kwargs` check those names themselves.

A recipe stops at a missing required section, an undeclared write, a result
that is not a `Model`, or any exception in a step. If an entry causes the
exception, it keeps its type and gains the attribute `recipe_position`, a
`RecipePosition` whose `index` counts entries from zero and whose `name` is
the step name, if the entry has one. A note such as `recipe[1]['sites']` shows
the same position in the traceback. When NetLab-Model refuses the result of a
step, the refusal keeps the source locations that NetLab-Model reports.

`run` executes the recipe inside a build session of NetLab-Model, which
[reuses unchanged text and checks a sample of the
builds](https://github.com/networmix/NetLab-Model/blob/v0.5.0/docs/results.md#group-the-builds-of-a-recipe).

The runner leaves the bandwidth resolution of the model as it is. If you set a
fixed `units.resolution`, choose one small enough for the smallest positive
capacity that the solver will see, including what remains of a link after a
circuit is cut.

### The record of a run

`run` returns the final model and a list with one `StepRecord` for each step
that it ran. An empty recipe gives an empty list. An entry holds the `name` of
the step, its `parameters` without the file paths, and these digests, all
SHA-256 with the prefix `sha256:`:

- `input_digest` and `output_digest` identify the models before and after the
  step. They cover the UTF-8 bytes of `write_model(model, compact=True)`.
- `input_digests` has one digest for each file parameter. It covers the bytes
  of the file and does not depend on the path.

The entry of an `augment` step also has
[`augmented_links`](#raise-the-capacity-of-chosen-links). An entry of
`equipment` or `ports` with `unused_names: allow` has
[`unused_names`](#one-table-for-several-designs) if names were left out. An
entry of `sizing` has [`assumptions`](#traffic-of-a-city-with-several-pops), and
one of `wiring` has [`single_device_links`](#wires-of-a-fixed-capacity) if a link
has only one wire at a site with several edge devices. The last entry of the record has `failure_pools`. These count the elements of the finished
model from which failure studies usually draw. Counting them adds nothing to
the model.

| Key | What it measures |
|---|---|
| `segment` | Highway segments, without corridors and access fibres |
| `segment_length` | Total length of those segments in the model's length unit |
| `metro_cable` | Physical carriers tagged `metro_cable` |
| `port` | Physical carriers tagged `port`. The `ports` step tags the ports of corridor wires `lh_port`, so they are not counted here |
| `device` | Devices with the role `core`, `leaf` or `spine` |
| `card` | Line cards, including those that serve corridor ports |
| `fabric` | Forwarding links tagged `fabric` |

Groups of devices and links that only hold other links are not counted, and a
pool with no members is zero. Lengths are added as written decimals and
converted to a number at the end. Every segment needs a length: otherwise the
run stops with a `ValueError` that names the segment, at the position of the
last entry.

### Start from a model and continue a recipe

Without `start=`, a recipe starts from an empty model. Pass a `Model` as
`start=` to begin from one that you built with `build_model`, read with
`read_model`, or received from an earlier run. A run leaves its input model
intact, so several recipes can share a prefix by starting from the same
returned model.

A run that starts this way records only its own steps. To get a combined
record with the original step indices, pass the records that produced `start=`
as `prefix=`. Each of them must have the fields described above and begin with
the digest at which the one before it ended, and the last `output_digest` must
be the digest of `start=`. This holds for the returned model and for a copy
saved with `write_model(model, compact=True)`, and it is checked even when no
steps remain to run. `check_records(records, model_digest=...)` makes the same
checks on stored records.

When NetLab-Model refuses the declarations of an
[`add`](#add-model-declarations) step, the refusal can point to declarations
of earlier steps, or to the step that last wrote a value in one of them. To
keep these locations across runs, pass an
`Origins(start_model)` tracker as `origins=` to the first run and its `copy()`
to each continuation.

To save intermediate states, pass a function `checkpoint(model, record)`.
`run` calls it after each new step, before it adds the final failure pools,
with the current model and the record that it is still extending. Copy the
entries of the record, and the tracker if you use one, to continue from that
point later.

## Add model declarations

`add` inserts sections of a model into the current one, and the combined model
is validated. Put it after the steps that create the records it refers to.
Your own demands, for example, belong between site generation and sizing.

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

To read the sections from a file, write `{"add": {"file": "demands.yaml"}}`.
The file may refer to anything in the current model, and its digest goes into
the record. One call takes either a file or inline sections, never both.

Names must be new within their section, where `network.nodes` and
`network.links` count as separate sections. Rules are appended in order. A
duplicate name is refused with the locations of the old and the new
declaration, also when the old one came from a file in an earlier step.

## Generate sites

The `sites` step places a group of site nodes in each city of the map. A city
is a named physical place tagged `attrs.kind: metro`, including one that no
route reaches. Leave highway junctions untagged. A carrier does not become a
city through this tag. A city may be nested under named places, as in
`UK/London`, but no part of its address may be indexed and one city may not
lie inside another.

`pops` is the number of points of presence (PoPs) in each city, which may be
zero. `dc_at` lists the full addresses of the cities that get a data centre
(DC), each once, and may be empty. The step refuses a map without cities and
an address in `dc_at` that is not a city.

The step replaces `network.nodes` and adds a physical place for every site.
Node groups follow the nesting of the city's place. A site has the same
address as its physical place, uses that place as its `location`, and has an
`attrs.role` of `pop` or `dc`. Links are left to the next step.

The input can be the result of `geography` or, as here, a model built
directly:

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

Run `site_links` after `sites`. It creates links of three kinds and writes the
kind to `attrs.kind`. For each kind you give a positive capacity in the
model's rate unit, which applies in both directions:

- `intra_metro` links connect every pair of PoPs within a city.
- `dc_to_pop` links connect each DC to every PoP in its city.
- `inter_metro_corridor` links follow the corridors between cities. On each
  corridor the PoPs at its two ends are paired in the order of their addresses
  in the model. If one end has more PoPs, the extra ones get no link there.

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

A link within a city runs over a physical cable of its own, tagged
`attrs.kind: metro_cable`, between the places of the two sites. The lengths of
these cables come from a simple picture of the city: its PoPs are evenly
spaced in address order on a ring of radius `attrs.radius`, the DC that
`sites` made stands at the first PoP, and each cable follows the shorter arc.
The cable from the DC to the first PoP therefore has zero length. A city with
more than one PoP needs a finite positive `attrs.radius`, in the model's
length unit.

A link between cities has its corridor as `via`, including the access fibres
at the ends. The metric of every link is the length of its cable or corridor
in kilometres, rounded up to a whole number and at least 1. The cable or
corridor itself keeps the unrounded length.

Names of links and cables contain both endpoints, and the name of a link
between cities also contains its corridor. Parallel links thus have different
names, and adding other sites does not change the existing ones.

## Generate or replay traffic

The `traffic` step replaces `demands` with traffic between the data centres,
which are the nodes with `attrs.role: dc`. It needs a model with `physical`
and `network.nodes`. Forwarding policy belongs to the study, and the step does
not set it.

`dc_power` maps the full address of every DC, and of no other node, to its
power in watts. `rate_per_power` is the offered traffic per watt in the
model's rate unit, so the matrix offers the total power times this number.
`model` selects how that total is divided into demands:

- `uniform` gives every ordered pair of distinct DCs the same rate.
- `gravity` gives a pair more traffic the more power its DCs have and the
  closer they are.
- `random_hose` draws one symmetric matrix per sample. It starts with random
  weights, fits the inbound and outbound totals of each DC to its power times
  `rate_per_power`, then averages the two directions of each pair. The fit is
  infeasible if one DC needs more than all the others combined or, with pairs
  within a city excluded, one city needs more than all the other cities
  combined. The step refuses those inputs. Rounding the pair rates can change
  the totals at a DC.

A network that carries every sample may still lose traffic under another
matrix with the same totals. Sampling cannot establish the worst load on a link
across all matrices allowed by the DC limits.

An integer `seed` is required and makes the random draws repeatable. Draws are
assigned to the DCs in the order of their addresses in the model, whatever the
order in which the map was discovered.

This example generates a uniform matrix, saves it and copies it into another
model:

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

### Shape the matrix

`matrix` names the demand set and defaults to `default`. The set holds the
demands `pair-1`, `pair-2` and so on, one for each direction and priority that
has a positive rate. A priority with a zero share and a pair whose rate is
rounded to zero get no demand, and a matrix without any demand is left out of
the model. With `pair_sets: true`, each `pair-N` is itself a set with all the
traffic of one pair of DCs, in demands such as `there-p0` and `back-p0`. A
rule on these sets treats a pair as a whole. The following one draws a single
growth factor for each pair:

```yaml
rules:
  - demands: default/*
    set: {scale: {mean: 1, distribution: lognormal, sigma: 0.3}}
```

`priority_ratios` divides the traffic into priorities. It maps each priority,
written as a decimal string such as `"0"` or `"2"` without leading zeros, to a
nonnegative share, and the shares must sum to one. Without it all traffic has
priority zero.

The options below apply only to `gravity` and `random_hose`. Group them
under the model name. For example, with `model: random_hose`, put
`tilt_exponent` under `random_hose`.

| Option | Generator | Default | Effect |
|---|---|---|---|
| `alpha` | `gravity` | 1 | Exponent of the power of each DC in the weight of a pair |
| `beta` | both | 1 | Exponent of the distance by which a weight is divided. `random_hose` uses it only with a positive `tilt_exponent` |
| `tilt_exponent` | `random_hose` | 0 | Multiplies each random starting weight by the distance factor raised to this power, so that a larger value favours near pairs |
| `jitter_stddev` | `gravity` | 0 | Sigma of the lognormal factor, with mean 1, drawn for each pair and priority |
| `max_partners_per_dc` | `gravity` | all pairs | Keeps a pair only if it is among this many largest pairs of at least one of its DCs |
| `carve_top_k` | `random_hose` | all pairs | Applies the same selection to a first fit, then fits the remaining pairs again |
| `min_distance` | both | 1 km | Distance that a shorter one is raised to, in the model's length unit |
| `exclude_same_metro` | both | `false` | Leaves out pairs within one city |

With `samples` above 1, `random_hose` generates that many matrices from separate
draws, named `<matrix>_1`, `<matrix>_2` and so on.

A positive `rounding` rounds the rates of `gravity` and `random_hose` to that
increment, in the model's rate unit. For each priority the generator rounds
the combined rate of each pair by `rounding_policy` (`nearest`, the default,
`ceil` or `floor`). If the rounded rates add up to less than the offered
traffic, it rounds the shortfall to a whole number of increments and gives one
each to the pairs that lost the most. It never removes an excess. The two
directions then share the rate of the pair equally.

### Distances

`gravity` and `random_hose` need the `geography` extra. They take each DC’s
centre from the nearest place that contains its location, or is its location, and
has `attrs.kind: metro`, and they project the `attrs.lat` and `attrs.lon` of
that city into metres. The projection is `EPSG:5070` with coordinates rounded
to one decimal place, as `geography_from_census` uses by default. If the map
was made with other settings, pass the same `target_crs` and
`coordinate_precision` here.

The distance is the straight line between the projected centres, raised to
`min_distance` if it is shorter. Each demand records it in
`attrs.euclidean_distance`, rounded up to a whole length unit of the model.

### Exact arithmetic

Numeric parameters are read as the decimals you wrote. Sums, products,
divisions and rounding to increments are exact, as are roots and powers with a
rational result. The projection, other roots and powers, random draws and the
iterative fit of `random_hose` use floating point. Each result enters the
next calculation at its exact binary value. Rates become ordinary model
numbers only when they are written.

### Replay a saved matrix

To keep a matrix, save the generated model with `write_model`. A `traffic`
entry whose only parameter is `file` copies the `demands` of that file into
the current model. The endpoints must exist there under the same addresses,
and the rate units must agree (`Gb/s` where none is written). If the saved
demands carry `attrs.euclidean_distance`, the length units must agree too
(`km` where none is written). The file must state its demands literally: the
step refuses variable references, blueprints and `expand`. Rules of the
receiving model apply to the copied demands.

## Size site links from traffic

Run `sizing` after `site_links` and `traffic`, and before wiring or any other
use of site blueprints. It reads the demand set named by `matrix` (`default`
if omitted) and sets the capacity of the three kinds of links that
`site_links` makes. The result is a budget for each pair of sites, which you
can reuse with different designs of the sites.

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

Sizing routes the selected matrix over the healthy site network. At each
site it divides traffic equally among the outgoing links on shortest paths,
including parallel links. `split_over_pops` can change this within a city.

### Traffic of a city with several PoPs

`split_over_pops` states how the traffic of a city divides over its PoPs:

| Value | How the traffic divides | Use it for |
|---|---|---|
| `ecmp` | At each site equally over the links on shortest paths. The metrics of all links count, also within a city | Routers that send over shortest paths, with ECMP or Open/R |
| `even` | First equally over the PoPs of the source city with a shortest route between cities, then equally over the links of each PoP. Only the metrics between cities count | A TE controller that uses every PoP |

`site_links` gives a link within a city a metric that grows with its length.
Suppose that a DC is 1 from `pop[1]` and 50 from `pop[2]`, and both PoPs have an
equally long corridor to the destination. With `ecmp`, `pop[1]` carries
all the traffic and `pop[2]` keeps the capacity it had. With `even`, each PoP
carries half. A second link from the DC to `pop[1]` does not change this: the two
links share the half of `pop[1]`. A PoP whose own routes between cities are longer
carries none of the traffic of its city.

With `even`, traffic takes the fewest links to a PoP of its own city, and among
equally long routes between cities those with the fewest links within cities. In
the cities on its way it divides at each site over the next sites or links on
these routes. Traffic from a PoP leaves the city there if that PoP has a shortest
route itself.

Without the parameter, sizing assumes `ecmp`, and the recipe is refused if
the routing domains do something else with the traffic that was sized:

- A domain in which some of this traffic starts or passes through has meshes, or a
  routing other than Open/R and ECMP over all shortest paths.
- The domains give a link another share of the traffic. For example, Open/R uses
  the larger of the two metrics of a link, and a domain without `transit` closes a
  route.

The finished model is checked in the same way, so it does not matter how a later step
sets the routing, in `domains` or with `rules`. The check divides the traffic of that
model with its own domains and with those that sizing found, and compares the two.
Demands of zero do not count, and every routing metric must be positive. It is a
refusal and not a warning, because the capacities would fit another routing than the
one that every later answer uses.

The capacities belong to the network and the demand at the step `sizing`. A later step
can change a metric, remove a link or change the demand, for example to study how the
sized network copes, and nothing is refused or sized again. If the capacities are to
fit the change, put `sizing` after that step. Otherwise, check the finished model with
a `placement` question.

A value that you write is accepted with any routing. Use this to compare several
kinds of routing on the same capacities, and check the result with a `placement`
question. For example, ECMP can overload a network sized with `even`.

The record of the step has the value used in `assumptions`, whether you wrote it
or not, for example `{"split_over_pops": "ecmp"}`. Without the parameter it also
has the routing `domains` of the sized model, with which the finished one is compared.

### Capacity of each link

Every link needs at least the larger of its two directed loads times
`headroom` (default 1.3, at least 1). Sizing divides rates continuously.
NetGraph rounds each demand up to whole units of the solver's resolution
and divides those units among next hops. At each split, the share of one
demand on one outgoing link can differ from its continuous share of the
arriving traffic by at most one unit. Remainders can add up on the same
link. This matters when a demand is only a few units or `headroom` is 1.
Run a `placement` question without failures on the finished network. If
rounding causes a loss, choose a finer `units.resolution` or increase
`headroom`.

Two additional minimums let you reserve capacity within a city.

1. Size the `inter_metro_corridor` links first. An idle corridor keeps its
   capacity. Sum the resulting corridor capacities at each PoP.
2. On a `dc_to_pop` link, reserve at least `dc_to_pop_factor` (default 1.2)
   times that sum at its PoP.
3. On an `intra_metro` link, reserve at least `intra_metro_factor` (default
   0.8) times the smaller of the two PoP sums.

Each result is rounded up to a multiple of `quantum`, in the model's rate
unit. If `quantum` is omitted or zero, the multiple is one rate unit. By
default a link never gets less than the capacity it already had. Set
`keep_base` to `false` to size it from the traffic alone. Budgets must be
whole numbers of rate units, so that wiring can split them. The step therefore
refuses, by link name, a fractional budget that an explicit quantum leaves and
a fractional capacity that it has to keep, also on an idle corridor.

The step has these requirements of its input:

- The matrix contains at least one demand, and each demand resolves to one
  site at each end. A positive demand needs a route between those sites,
  even within one city.
- The model has at least one link between cities. Every routing metric is a
  positive integer. A corridor has one metric for both directions. Within
  a city each direction can have its own metric.
- With `ecmp`, a single domain covering every router can use `open_r`. In
  its settled state each link costs the larger of its two metrics and needs
  both directions. Declare this domain before sizing if the metrics of a link
  differ by direction. A drain policy alone leaves the healthy routes unchanged.
- For each pair, a router can carry traffic if it belongs to no routing
  domain or if one of its domains contains either endpoint or allows
  `transit`. Sizing uses the shortest paths through these routers, including
  paths through nodes outside the sites. If any of those paths needs a link
  that sizing cannot provision, the step names the link and stops.
- Sizing refuses path exclusions on the selected traffic. With them, set
  capacities explicitly and check them with a placement question.
- Each site link is a named link of its own under the top-level
  `network.links`. Counted links, links declared inside a node and
  declarations that expand to several site links are refused, as is a plain
  link between sites without one of the three kinds.

Other links stay unchanged, and so do links that are already wired. Demand
rates, demand scales and kept capacities enter the calculation at the exact
values of the model, and the factors and the quantum as the decimals you
wrote. Wiring and failures can change which links carry the traffic.

## Raise the capacity of chosen links

`augment` makes chosen links wider than the budget that `sizing` computed. Run
it after `sizing` and before `wiring`, so that the later steps provide the
wires, optics and ports for the new capacity. Each entry of `links` selects
links with `match`, as a model rule does, and multiplies their capacity by
`factor`, a number above 1. The links keep their ends, metric and carrier. An
empty list changes nothing, so a study can switch the step on in some variants
only.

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

The record of the step lists every raised link in `augmented_links` with its
capacity `before` and `after`. Read it to see what a selection reached,
because two cities can have links over several routes. Add `via` to `match` to
choose one route.

Only the selected links change. `sizing` does not run again, so the links
inside a city keep their capacity unless an entry selects them as well. The
factor applies to the capacity in the model that the step receives, and a
recipe that runs again starts again from the sized budget.

The step fails if an entry selects no link, if its factor is 1 or less, or if
a new capacity is not a whole number of model units. It also fails if an entry
selects a link that it cannot raise:

- a link that an earlier entry or an earlier `augment` step of the recipe has
  raised
- a link with zero capacity, or with a capacity that a rule supplies
- a counted link, a link declared inside a node, or a link that is already
  wired

To put a second link on the same route instead, use `add` after `sizing` and
repeat the metric, carrier and kind of the first link:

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

If you add it before `sizing`, the two links share the traffic. That does not
always make their budgets smaller, because `sizing` rounds each one up and by
default keeps at least the capacity that the link had. Write the `via` of the
second link in any case. The model accepts a link without one, but no cut of a
road takes such a link down, and the `ports` step refuses it.

## Wire a sized site network

`wiring` turns sites into devices and site links into wires. It needs plain
site links with their capacities, such as the output of `sizing`. `pop` names
the [site blueprint](#site-blueprints) for the PoPs, by default
`single_router`. To use the design in some cities only, list them in `at`. The
other PoPs then get `single_router`. A blueprint that the model already
defines can serve as the PoP design too. The site library is added to the
output.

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

Each site link stays in the model as the holder of its wires, with the same
name and endpoints. A wire keeps the kind, the metric and the physical carrier
of the link, including the counts of named circuits. Wires end at the devices
with `attrs.edge: true`. For the locations of sites and for this mark,
inherited values and model rules count. A DC site such as `A/dc` has a single
device, `A/dc/dc/dc`.

By default the step makes as many wires as the larger side has edge devices.
The devices of both sides are paired in model address order, and those of the
smaller side are repeated equally often. The step refuses a link whose sides
cannot be paired this way. It [divides the budget into whole
units](#split-a-wire-budget) for each sending end separately and refuses a
fractional budget.

### Wires of a fixed capacity

With `wire_capacity`, every wire has that usable capacity, a positive number
in the model's rate unit, and the budget determines how many wires there are:
3,200 Gb/s at 800 Gb/s gives four, however many devices the sites have. The
budget must be positive, the same in both directions and a whole multiple of
the wire capacity in decimal arithmetic. The refusal names the link and its
budget.

These wires are spread over the parts of a site, so that the loss of one part
leaves other wires of the link. A part is a device or a record that holds devices,
such as a rack or a hall. Such a record can fail as a whole, and all its devices
fail with it. A link first takes whole rounds, with one wire on every edge device of
the site in each. The wires that remain are too few for another round. The step
divides them equally among the halls, then among the racks of each hall and the
devices of each rack, as far as these have devices for them. If the division leaves
a wire over, it goes to the part with the most places left. The names of the wires
follow from the devices chosen in this way, so `w01` and `w02` can be in one rack
although the link also reaches another.

For example, a site has a rack `a` with two routers and a rack `b` with four. A link
of four wires has two in each rack, and one of five wires has two in `a` and three
in `b`. One of seven wires has a whole round and one wire more, so two or three in
`a`. If `a` had only one router, every link of two or more wires would end on it.
A small rack thus needs more ports for each router, and its routers carry a larger
share of the traffic. If the devices do not fail together, for example because the
records only tell old routers from new ones, write them beside each other in the
site, such as `old: {count: 1}` and `new: {count: 3}`. Each is then a part of its
own, and their numbers of wires differ by at most one. This also holds if all
records of a level have equal contents, as in the [site
blueprints](#site-blueprints).

To compare the places that are left, the step gives every device the same number of
places, the smallest with which it can spread the wires of all links in this way.
The first link thus leaves the only router of a small rack to a later one that
needs it. The step does not try all wirings, so in rare cases another one with equal
shares needs fewer ports on the fullest device. How many ports a platform has is
known only to [`equipment`](#equip-a-wired-network) and `ports`. If they do not
suffice, these steps name the device, the ports that it needs and has, and the
links that use them. You can then [move the end of a wire](#move-the-end-of-a-wire).

A change of the network can move wires that you did not touch. The step goes through
the links in a fixed order, so a new link can change the devices of those after it.
It can also change those before it if the devices now need more places. A new device
can change all links of its site. While the devices of the site and the number of
wires of a link stay the same, its wires stay on their devices if the same devices
get the wires that remain after the whole rounds. It is not enough that the link
uses the same devices: with four wires on three devices it always uses all three,
but its wires move if another device gets the fourth. If no wire remains, the first
one follows the wires of the links before it and can move with them.

The step looks at each site by itself and only at how its devices are nested. It
does not see cables, places or power that parts of a site share, nor which part the
other end of a wire is in.

A link of a single wire ends on one device of each site, whatever the design. The
record of the step lists such links in `single_device_links`, with that device for
each site that has several edge devices. Use a smaller `wire_capacity` to give the
link more wires.

The order in which links are declared has no effect. The step handles them by
the declaration order of their sites, and links between the same sites by
kind, budget, metric in each direction, carrier and finally name.

### Move the end of a wire

If a device has too few ports and you want to keep its platform and the design, end
one of its wires on another device. Add a [step of your own](#model-recipes) between
`wiring` and `equipment` that rewrites this end. Every new run then repeats the
change.

Here the only router of rack `a` has one port, but two links need it. The step moves
one wire of the link `P-T` to rack `b`. The model now fits, but this link loses both
wires if `b` fails.

```python
from netlab_model import build_model, model_document
from netlab_topogen import Step, equipment, run, wiring

router = {"attrs": {"edge": True, "role": "core"}}
two_racks = {
    "a": {"nodes": {"r": router}},
    "b": {"nodes": {"r": {"count": 3, **router}}},
}
racks = {
    "components": {
        "Box": {"attrs.ports": 1},
        "ZR": {"attrs.capacity": 800},
    },
    "blueprints": {"two_racks": {"nodes": two_racks}},
    "network": {
        "nodes": {site: {"attrs.role": "pop"} for site in ("P", "S", "T")},
        "links": {
            f"P-{site}": {
                "ends": ["P", site],
                "capacity": 1600,
                "attrs.kind": "inter_metro_corridor",
            }
            for site in ("S", "T")
        },
    },
}


def move_wire(model):
    document = model_document(model)
    wires = document["network"]["links"]["P-T"]["links"]
    assert wires["w01"]["ends"][0] == "/P/a/r"
    wires["w01"]["ends"][0] = "/P/b/r[3]"
    return build_model(document)


model, _ = run(
    [
        {"wiring": {"pop": "two_racks", "wire_capacity": 800}},
        {"move_wire": {}},
        {"equipment": {"platforms": {"core": "Box"}, "optics": {"core->core": "ZR"}}},
    ],
    steps={
        "wiring": wiring,
        "move_wire": Step(move_wire, reads=("network.links",), writes=("network.links",)),
        "equipment": equipment,
    },
    start=build_model(racks),
)
```

The first of the two `ends` of a wire is at the first end of its site link. Check
the old value before you replace it, as above, because a change of the network can
move the wire.

### Demands of data centres

A demand that ends at a DC site is moved to the device of that site. This
works if the end is the address of the site, a list with that one address or
`{nodes: address}`. The form, rate and priority of the demand stay the same.
The step refuses a demand that reaches a DC site through a filter, condition,
label, template or parameter. Write the site address directly, or add such a
demand after wiring with the address of the device.

## Equip a wired network

Run `equipment` after `wiring` to assign platforms to devices and optics to
the ends of the wires between sites. The components must already be in the
`components` section of the model.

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

`platforms` maps the `attrs.role` of a device to a platform component. Each
device with that role gets one platform, and devices of other roles stay as
they are.

`optics` maps `local_role->remote_role` to the optic at the local end of a wire
between sites. Unless the map is empty, every such wire with positive capacity
needs an assignment at both ends. An optic must have a positive
`attrs.capacity` in the model's rate unit.

`fabric_optics` has the same form and replaces the optics on the links inside
sites, which have `attrs.kind: fabric`. An end whose pair is not in the map
keeps the optics of its design, as they are written there. So does an end that
already has the optics of the map. If the `hardware` of a link is one variable
with the optics of each end, replacing one of them writes both into the link,
and the other no longer follows the variable.

Each end gets the smallest whole number of optics that covers the capacity of
the wire. At 800 Gb/s per optic, a wire of 1601 Gb/s needs three at each end.
If the capacities of the two directions differ, both ends must cover the
larger one, because the wire is full-duplex. The capacities are compared as
written decimals.

If a platform declares `attrs.ports`, the installed optics must fit that
many sockets per platform. An optic takes one socket unless it declares
its own `attrs.ports`. The check includes default optics and optics inside
the site. A wire end without optics contributes no sockets to this check.
If you assign only platforms and no optics are installed, `equipment`
cannot check port demand. Use the [ports step](#place-ports-and-line-cards)
to check circuits and line card layouts. Both steps need a declared limit
to detect a shortage. The refusal lists the links with ports on the device. Choose
a larger platform, wire the site with more devices or [move the end of a
wire](#move-the-end-of-a-wire).

A wire with zero capacity in both directions gets no optics and adds no cost
for them. If such a wire still has an optic once all rules of the model have
been applied, either written explicitly or as the default optic of a platform,
the step refuses it and names the wire and the device. A fabric link with zero
capacity keeps the optics of its design. The capacities of wires stay
unchanged.

The step writes a platform into the record of the site, once for all devices
of a family such as `leaf`, and the optics of a wire into the record of that
wire. A later step or an edit of the written model can change them there. To
give one device another platform, add a record for it, such as `'leaf[3]'`,
beside that of its family. A device that you add to the family later, for example
through a variable in its `count`, gets the platform too.

The step writes a model rule instead where the record serves devices or links that
need different hardware, where it is read from `vars`, and where the device or the
wire has hardware already. The model then compares both statements and is refused
if they differ, also after a later change of the variable.

### One table for several designs

The variants of a study can have different devices: a PoP of one router has no
spines. By default the step refuses a role or pair in its maps that matches
nothing in the model, which also catches a misspelt name. With `unused_names: allow`
it ignores such entries, so that all variants can share one table:

```yaml
- wiring: {pop: $pop}
- equipment:
    platforms: {core: CoreRouter, leaf: LeafRouter, spine: SpineRouter}
    optics:
      'core->core': 800G-ZR+
      'leaf->leaf': 800G-ZR+
    fabric_optics:
      'leaf->spine': 1600G-2xDR4
    unused_names: allow
```

The names of components are still checked, and a wire between sites without an
optic in the map is still refused. A misspelt role in `platforms` is not
refused: its devices get no platform and add no cost. The record of the step
therefore lists the entries that matched nothing in `unused_names`, by option,
such as `{platforms: [cor], fabric_optics: ['leaf->spine']}`. A name that
appears there for every variant is probably a mistake. The value of `unused_names`
can come from `vars`, like every other option.

### Optics inside a site

The step counts the optics of `fabric_optics` in the same way as those of
`optics`: a fabric link of 3200 Gb/s needs two optics of 1600 at an end, or 32
of 100. The ports that they take are then checked against the platform.

A design states the optics of a link once for all of its copies, and the step
changes that statement. It must be on the link itself, beside `ends`, as one
optic for both ends or as one under the name of each end. Both fields can read
their values from `vars`. The step then writes the new optics on the link and
leaves the variable as it is. The step refuses a map that would need different
optics where the design has a single statement.

A link without optics gets those that the map names, at the ends that it names.

## Place ports and line cards

`ports` divides each wire between sites into physical circuits, one for each
port, so that a study can fail a single port or a line card. Run it after
`equipment`, or on an equipped model with `start=`. Links inside sites are not
changed.

### Ports

`port_size` is the capacity of one port in the model's rate unit, 800 by
default. A wire gets enough whole ports for its larger direction: with size
800, a wire of 1601 takes three. The wire then runs over one circuit per port,
and its capacity in each direction is divided equally among them. The step
keeps the capacity and the metric of every wire in both directions and refuses
the model if it cannot. Sizes and capacities are compared as written decimals.

The circuits are placed on the carrier that the wire used before, and replace
that carrier in the `via` of the wire. A wire
within a city (`intra_metro` or `dc_to_pop`) needs a cable tagged
`attrs.kind: metro_cable`, and its port circuits are tagged `port`. An
`inter_metro_corridor` wire uses its corridor, and its port circuits are
tagged `lh_port`, so a study that draws failures of city ports does not draw
them. A cut of a cable takes down all of its ports, and a cut of a highway
segment takes down the ports in every corridor over that segment.

A wire with zero capacity gets no ports. It keeps its carrier unless other
wires put ports on that carrier, in which case its `via` is removed.

The step places these conditions on a wire that it rewrites:

- Its `via` names one cable or corridor, without a count of circuits. It is
  written on a link under `network.links` or supplied by a top-level link
  rule, not inside a node or a blueprint. A wire with positive capacity and no
  `via` is refused.
- Each device is located at the end of that carrier or at a place inside it.
  If the carrier ends at a finer place than the location of the device, move
  the device to that place.
- No link rule that matches on `via` or `via.*` reaches the wire, before or
  after its carrier changes. Write the values of such a rule on the wires, or
  select them by another field.

### Line cards

Without `ports_per_card` the ports belong to no card. The parameter maps names
of platform components to the number of ports on one of their cards. Each must
be installed on at least one device. With `unused_names: allow`, as in
[`equipment`](#one-table-for-several-designs), it is enough that the model
defines the component. Devices with other platforms get no cards. The ports of
a device fill its cards in the order of the wire names, so the order in which
wires are declared does not matter.

A card is a place inside the location of the device, and the ports on it end
there, while the device stays where it was. Losing a card therefore takes down
its ports but not the device.

The step also checks that the ports fit. On a platform component,
`attrs.ports` limits the number of sockets and `attrs.slots` the number of
card slots, each as a nonnegative whole number per installed unit. For a
platform in `ports_per_card`, the slots times the card size limit the sockets
too. The end of a wire occupies the larger of its number of ports and the
number of sockets that its optics need. An optic needs one socket unless its
component sets `attrs.ports`. Optics of the links inside a site count as well.
A model in which a device needs more sockets than it has is refused.

## Site blueprints

A site blueprint describes the devices of a site and the links between them.
[`wiring`](#wire-a-sized-site-network) uses the packaged library, which has
four designs for a PoP and one for a data centre:

| Blueprint | Devices, by `attrs.role` | Links inside the site |
|---|---|---|
| `single_router` | 1 `core` | None |
| `clos_l16_s4` | 16 `leaf` and 4 `spine` | Every leaf to every spine, 3200 each |
| `dragonfly_a3_h2_g7` | 7 groups of 3 `leaf` | 800 each: full mesh in a group, one link between any two groups |
| `dragonfly_custom_g4` | 4 groups of 4 `leaf` | Full mesh of 3200 in a group. Groups form a ring, with one link of 800 between equal positions of neighbours |
| `dc_region` | 1 `dc` | None |

All devices except the spines have `attrs.edge: true` and can end a wire to
another site. The internal links have `attrs.kind: fabric` and state the
optics at each end. The library assigns no platforms and does not connect
sites.

The library defines two optics, `800G-DR4` with `attrs.capacity: 800` and
`1600G-2xDR4` with 1600. To use your own price and power, define a component of
the same name in the `components` of the model. It replaces the one of the
library as a whole. Its `attrs.capacity` must be the same, because the designs
state how many optics each end has. `wiring` refuses any other capacity, and a
component that states none. A part of another capacity needs a name of its own
and is selected with [`fabric_optics`](#optics-inside-a-site), which counts the
optics again.

You can also use the library in a model that you write by hand. Save this as
`site.yml`:

```yaml
network:
  nodes:
    west:
      blueprint: clos_l16_s4
```

Then read it together with the library:

```python
from importlib.resources import as_file, files

from netlab_model import read_model

library = files("netlab_topogen").joinpath("site_blueprints.yml")
with as_file(library) as path:
    model = read_model("site.yml", libraries=[path])
```

## Split a wire budget

`split_capacity(budget, wire_names)` is the function that wiring uses to
divide the capacity of a link among its wires, in whole units and without a
remainder. Every wire gets the whole quotient, and the first names in Python's
string order get one unit more until the remainder is used up. The result maps
the names, in that order, to integers that sum to the budget.

```python
from netlab_topogen import split_capacity

assert split_capacity(11, ["w02", "w01"]) == {"w01": 6, "w02": 5}
```

The function handles one direction. For a link with two directions, call it
with the budget of each.

A budget is a float or any `numbers.Rational`, including NumPy integers and
`Fraction`, but not a boolean. It must be finite, nonnegative and whole. A
float counts at its exact binary value. A budget of zero gives every wire zero
capacity. The names are any iterable of distinct strings that are not blank. A
single string or bytes object raises `TypeError`. An invalid budget, an empty
iterable and an invalid or repeated name raise `ValueError`.

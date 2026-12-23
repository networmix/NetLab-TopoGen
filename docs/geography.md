# Geography for network recipes

Start from a saved map of places and physical routes, or generate one from
US Census archives. Pass the result to the [site and link steps](recipes.md#generate-sites).

## Read a geography file

The `geography` step loads a NetLab-Model YAML document containing
`physical` and optionally `units`. It replaces only `physical` in the
recipe's model. The effective length units must agree. On either side, leaving out
`units.length` means kilometres (`km`). If any physical record declares
`delay`, `delay_per_length`, `time_to_failure`, `time_to_repair` or
`mitigation_time`, the effective time units must also agree. Leaving out
`units.time` means seconds (`s`). A unit mismatch identifies both units
and the input file. If replacing `physical` leaves a recipe reference
unresolved, the refusal names the reference and the geography file.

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

## Download the geographic data

Create a `data/` directory in your working directory and save these files there.
Keep the ZIP files as downloaded. Install the geography extra with
`python -m pip install 'netlab-topogen[geography]'`.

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

The command writes `census.geo.yaml` with two metro places and one corridor
about 870.46 km long. Pass the file to the [geography step](#read-a-geography-file).
The settings file uses the same keys as the Python step. The command starts
with an empty model, so distances and radii are in kilometres. Without `--settings`,
the command uses the step's defaults. To generate Census geography as part of a recipe, use
[`geography_from_census`](#generate-geography-from-census-data).

## Generate geography from Census data

The `geography_from_census` step reads the three local [Census ZIP files](#download-the-geographic-data)
and replaces `physical`. Distances, lengths and radii use `units.length`
from the recipe's model, which defaults to kilometres. The recipe record
identifies each input archive by its bytes.
When starting from an empty model, save the returned model with `write_model`
and reuse it with `geography`. To extract geography from a larger recipe,
save the generated `physical` section with its resolved length unit written
as `m` or `km`. You may omit `units.length` for kilometres.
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

In [`settings`](../netlab_topogen/schemas/geography_settings.json), use the geographic options in `projection`, `clustering`,
`highway_processing`, `corridors` and `validation`. Omit a setting to use
its default. For integer settings such as `k_paths`, use an integer such as
`1`. The recipe rejects `1.0` and booleans for those settings. Unknown settings
are refused. Set `clustering.metro_clusters` to at least 2. Each pattern in
`clustering.override_metro_clusters` selects the largest urban area whose
name matches the case-insensitive regular expression. The patterns must
select distinct areas. City names use the Census area name and code.
Each metro records its Census area name in `attrs.name`, such as
`Dallas--Fort Worth--Arlington, TX`, for labels on a map. The step refuses a
selected area with a dollar sign in its name, because a model would read a
variable there.
Each metro records its ring radius in `attrs.radius` in the model's length
unit. The site-links step uses it to give local cables their lengths.

Each metro centre has `attrs.lat` and `attrs.lon` in WGS 84 degrees at
full precision. A road junction (`junction-N`) has them only where a map
needs them: at every fork, and at the bends that keep the roads in place.
Any other junction is written as `{}`. Its place follows from the lengths:

- Follow the road both ways to the nearest places with coordinates.
- Take the junction's share of the road length between them.
- Go that share of the great circle from one to the other.

This place is within 500 m of the junction. The limit counts the rounding of
the written coordinates to five decimal places, at most 0.8 m per point.
Which junctions have coordinates depends on the retained roads, not on the
order of the corridors. The step measures lengths in the projected plane, so
a great circle between two written places can exceed the stored length.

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
   For export, the step adds the decimal lengths of a contracted road's
   measured pieces and converts the sum to the model's length unit before
   rounding to a stored number.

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

### Select highway and metro carriers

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

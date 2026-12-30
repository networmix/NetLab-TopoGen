# Geography for network recipes

A recipe starts from a map of cities and of the physical routes between them.
You can read a map from a file or generate one from US Census archives, and
pass the result to the [site and link steps](recipes.md#generate-sites).

## Read a geography file

The `geography` step loads a NetLab-Model YAML document that contains
`physical` and may contain `units`, but no other section. Save this example as
`fork.geo.yaml`:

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

A city is a place tagged `attrs.kind: metro`, and a road junction is a place
without that tag. Each carrier states its `length` and its kind: `segment` for
a piece of highway, `access` for the fibre between the centre of a city and
its nearest road point. A corridor lists the chain of its carriers under
`segments`, and NetLab-Model checks the chain and adds up the length, access
fibres included. Write a carrier that several corridors share once and name it
in each of them. To draw highway cuts in proportion to length, select the
carriers with `attrs.kind: segment`, which leaves the access fibres out.

The step replaces `physical` in the recipe's model and nothing else. The
length units of the file and the model must agree, where a missing
`units.length` means kilometres (`km`). The time units must agree too if any
physical record in the file states `delay`, `delay_per_length`,
`time_to_failure` or `time_to_repair`, and a missing `units.time` means
seconds (`s`). The error for a mismatch names both units and the file. If the
model refers to a physical element that the new map does not have, the refusal
names the reference and the file.

If the map comes from data of somebody else, state the credit in
`attrs.data_source` of any physical object, with the holder and the name of the
data:

```yaml
physical:
  A: {attrs: {kind: metro, data_source: "Example Survey, Road Atlas"}}
```

The steps after it keep the attribute, and a program that draws the network can
show the credit. A [generated map](#what-the-map-contains) has it at every city.

## Download the geographic data

Generating a map needs the geography extra, installed with
`python -m pip install 'netlab-topogen[geography]'`, and three files from the
US Census Bureau. Save them in a directory `data/` and leave them zipped:

- [Urban areas
  (2020)](https://www2.census.gov/geo/tiger/TIGER2020/UAC/tl_2020_us_uac20.zip)
- [Primary roads
  (2024)](https://www2.census.gov/geo/tiger/TIGER2024/PRIMARYROADS/tl_2024_us_primaryroads.zip)
- [State boundaries
  (2024)](https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_state_500k.zip)

The command `netlab-topogen generate` turns them into a geography file. To
build the corridor between Nashville and New Orleans, save these settings as
`census-settings.yml`:

```yaml
clustering:
  metro_clusters: 2
  override_metro_clusters: [Nashville, New Orleans]
```

Then run:

```bash
netlab-topogen generate \
  --uac-polygons data/tl_2020_us_uac20.zip \
  --tiger-roads data/tl_2024_us_primaryroads.zip \
  --conus-boundary data/cb_2024_us_state_500k.zip \
  --settings census-settings.yml \
  -o census.geo.yaml
```

This writes `census.geo.yaml` with two cities and one corridor about 870.46 km
long, ready for the [`geography` step](#read-a-geography-file). The command writes
compact JSON, which the model reader accepts with this filename. The settings
file has the same keys as the `settings` parameter of the Python step
described below, and without `--settings` the defaults apply. Lengths,
distances and radii are in kilometres, because the command starts from an
empty model.

## Generate geography from Census data

Within a recipe, the step `geography_from_census` reads the same [three
files](#download-the-geographic-data) and replaces `physical`. This example
builds the corridor of the previous section:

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

Lengths, distances and radii, in the settings as well as in the result, use
the `units.length` of the recipe's model, by default kilometres. The record of
the run identifies each archive by the digest of its bytes.

To reuse a map without generating it again, save it and read it back with
`geography`. If the recipe started from an empty model, save the returned
model with `write_model`, as above. From a larger model, save the `physical`
section together with its `units.length`, which you may omit for kilometres.

### Choose the cities and roads

[`settings`](../netlab_topogen/schemas/geography_settings.json) groups its
options into `projection`, `clustering`, `highway_processing`, `corridors` and
`validation`. Omit an option to use its default. Unknown options are refused,
as are decimals such as `1.0` and booleans where an integer is required.
`projection.target_crs` sets the projected coordinate system for road and
access-fibre measurements. It must use metres and defaults to `EPSG:5070`.

The step builds the network of corridors in four stages.

1. **Roads.** The step keeps the primary and secondary roads of the archive,
   classes `S1100` and `S1200`. To choose others, list their Census codes in
   `highway_processing.highway_classes`. A code in your list that no road has
   is refused, and the error lists the classes of the archive. Each road vertex
   moves to the nearest point of a grid whose spacing is
   `highway_processing.snap_precision` (default 0.01 km). Vertices on the same
   grid point merge, which joins the roads that meet there. A road edge is
   measured as the straight line between two consecutive moved vertices. Graph
   validation checks the whole road network. It warns of vertices whose degree
   exceeds `validation.high_degree_warning` (20) and refuses the graph if any
   degree exceeds `validation.max_degree_threshold` (1000). If the resulting road
   network is in several pieces, the step then keeps the one with the most
   road length, counting each edge once. Between pieces of equal length it
   keeps the one with the smallest vertex, comparing x and then y.
2. **Cities.** The step takes the `clustering.metro_clusters` urban areas with
   the most land, 30 by default and at least 2. To leave certain areas out,
   list patterns in `clustering.exclude_metro_clusters`. To make sure that
   certain areas are on the map, list patterns in
   `clustering.override_metro_clusters`. Both lists use regular expressions,
   matched without regard to case. Exclusions remove all their matches first.
   Each override then selects the largest remaining area that it matches, and
   the overrides must select different areas. The areas with the most land take
   the places that are left. If a pattern matches no area, an override matches
   only excluded ones, or too few areas remain, the step refuses the settings.

   Each city gets a straight access fibre to the nearest vertex of the road
   network. The step refuses a city farther from it than
   `validation.max_metro_highway_distance` (default 10 km), a city with two
   equally near vertices, and two cities with the same nearest vertex. See
   [cities without a connected road](#cities-without-a-connected-road).
3. **Pairs.** Each city proposes the `corridors.k_nearest` (default 3) cities
   nearest to it in a straight line. `corridors.max_edge` limits the
   straight-line distance of a proposed pair and
   `corridors.max_corridor_distance` its distance by road, which is the
   shortest road route between the two access vertices. Neither limit is set
   by default, and a pair exactly at a limit is kept. The step then goes
   through all pairs from the shortest road distance to the longest, pairs of
   equal distance in the order of their Census area codes. It adds a pair if
   its cities are not yet connected, or if losing one of the pairs chosen so
   far would separate them. The two limits do not apply to these additions.
4. **Routes.** Each pair gets up to `corridors.k_paths` routes, one by
   default, and each route becomes a corridor. They are the shortest paths
   without repeated points, by the sum of the unrounded edge lengths with the
   access fibres. The degree checks run again on the graph with the cities attached.

The result is one connected network of corridors, and with three or more
cities it stays connected when any one corridor is lost. This does not hold
for the loss of a road. Corridors may share highway segments, and losing one
segment takes down every corridor that uses it, which can disconnect cities.

The choice of a road piece, the order of pairs and the road limit compare
lengths in whole millimetres. Each edge is rounded once, so the sums are exact
and 100 m plus 200 m of road equals 300 m. A diagonal road divided into more
edges can therefore differ by up to half a millimetre per edge. The road limit
itself is rounded to the nearest millimetre. The `length` written to the model
is instead the sum of the measured pieces as decimals, converted to the
model's length unit and only then rounded to a stored number.

A coarser grid merges more road vertices, but it can also separate vertices
that met on the finer one. It changes the measurements as well: the same road
can become longer or shorter, and a city can get another access vertex. If a
city exceeds the access limit, look at the distance in the error before you
increase `validation.max_metro_highway_distance`.

### Cities without a connected road

The national file holds only primary roads (class `S1100`). Where a primary
road ends and an ordinary highway goes on, the network is interrupted, and a
city behind the gap is far from the piece that the step keeps. McAllen, TX, the
58th largest area, has a primary road 6 km away, but the kept piece is 180 km
away. Even over the pieces between them there are two gaps of about 75 km, and
the file does not say which roads fill them. A map of 60 cities is therefore
refused. The error lists every such city with the distance to the nearest vertex
of the kept network. It also gives the distance to a closer road vertex that is
not connected to it, when there is one. You can go on in three ways:

- Leave the city out. The 61st largest area then takes the last place:

  ```yaml
  clustering:
    metro_clusters: 60
    exclude_metro_clusters: ['^McAllen, TX$']
  ```

  You can also name the cities that the map must have, in
  `clustering.override_metro_clusters`.
- Raise `validation.max_metro_highway_distance` above the distance in the error.
  The access fibre is a straight line to the chosen road vertex. A failure law
  that selects highway segments leaves this fibre in service.
- Give `tiger_roads` an archive that also has the secondary roads (class `S1200`)
  of the region, in one layer with the primary ones. The step uses both classes
  by default, and roads connect where their vertices meet on the grid.

### What the map contains

A city is named after its Census area and the code of that area, for example
`metro-nashville-davidson-` and the code. `attrs.name` has the full Census
name for labels, such as `Dallas--Fort Worth--Arlington, TX`, and
`attrs.data_source` the credit `U.S. Census Bureau, TIGER/Line`. An area with a
dollar sign in its name is refused, because a model would read a variable
there. The centre is a representative point inside the urban area. Its
projected coordinates in metres are rounded to
`clustering.coordinate_precision` decimal places (default 1), then converted
to WGS 84 degrees for `attrs.lat` and `attrs.lon`. `attrs.radius` is the
radius of a circle with the city's land area, limited to
`clustering.max_uac_radius` (default 100 km). It is rounded to
`clustering.area_precision` decimal places (default 2) in kilometres before
conversion to the model's length unit. The [`site_links` step](recipes.md#connect-sites)
uses this radius to compute the lengths of cables within the city.

Only roads and access fibres that a corridor uses are written. A city centre
that lies on a road vertex needs no access fibre and has none.

Road junctions are named `junction-N`. Each has its coordinates, rounded to five
decimal places (at most 0.8 m per point). Lengths are measured in the projected
plane, so the great circle between two written places can be longer than the
stored length.

### Join road segments

By default every stretch of road between two junctions is a segment of its
own, and a junction stays where a road without a corridor branches off. To get
fewer segments, set `corridors.max_joined_length` in the settings, in the
model's length unit:

```yaml
corridors:
  max_joined_length: 25
```

Segments are then joined into segments of at most this length, where a map can do
without the junction between them: at no fork, and at no bend that moves the road
by more than 500 m from the great circle between the ends of its segment. A
segment that is already longer stays as it is. The junctions between joined
segments disappear, and everything else keeps its name.

Joining keeps the following:

- the length of every corridor, up to the rounding of a sum to a stored number
- the length of a corridor in every city, because only segments with the same
  `attrs.metros` are joined
- the delay of a corridor, if all segments that were joined have the same
  `delay_per_length`
- the forks and the bends that matter, so a map shows the same roads
- the corridors that a cut takes down: all corridors on a joined segment use
  the whole of it

The segments that are joined have the same attributes. They differ only in
their names, their ends and their length. A rule or a failure set that tells
them apart by one of these can therefore give another result on the joined
map. For example, a selection of the segments longer than 3 km contains no part
of a road with segments of 1, 2 and 3 km, but it contains the joined segment of
6 km. If a rule sets `delay_per_length` on such a selection, the delay changes
too. Select segments by `attrs.kind` or `attrs.metros` to treat the parts of a
road alike.

Joining changes failure laws that depend on the number of segments. For a corridor
of 4 km in segments of 1, 1 and 2 km, beside another corridor with one segment
of 4 km:

| Failure set over the segments | Chance to lose the first corridor | After joining |
|---|---|---|
| `any: 1` with `weight_by: length` | 1/2 | 1/2 |
| `any: 1` | 3/4 | 1/2 |
| `probability: 0.1` | 0.271 | 0.1 |

For a single cut drawn in proportion to length, the chances stay the same
when the failure set contains either all the segments of each joined stretch
or none. Other laws depend on how the road is divided:

- With `any: 2` or more, cuts that could fall on separate parts of a stretch
  now compete for one joined segment. This changes which combinations of
  roads can be cut and their chances. If fewer segments than `any` asks for
  remain, the model is refused.
- With `probability`, a corridor of fewer segments fails less often.
- With a `mean` in `time_to_failure`, fewer segments give fewer failures. With
  a `rate` per length, the expected number of cuts stays the same while the road
  is up. A road under repair cannot be cut again, so `probability: steady_state`
  and runs over time still change, by little if repairs are short compared with
  the time between cuts.
- A drawn study can give different cases with the same `seed`, even where the
  chances are the same.

A selection by the name of a segment or of a junction that disappeared no
longer finds it. If segments should fail independently, or if you compare with
results on a map without joining, leave the setting out.

### Select highway and metro carriers

Census generation cuts a road or access fibre wherever it enters or leaves
a city circle. The circle has radius `attrs.radius` around the centre of the
city in the projected plane. The cuts follow each straight step of the
snapped road, including bends between junctions. A point of tangency alone
adds no city length. Each piece lists all cities that contain its interior
in `attrs.metros`, in name order. Outside every city the attribute is absent.

A boundary place has a name of the form `boundary-N-I` and coordinates. All
corridors on the same road use the same pieces, in travel order. Cuts come
after route selection. Their positions along a straight step are rounded to
the nearest nanometre before taking differences for the lengths.

To leave city roads out of highway cuts, select the segments without this
attribute. To select the carriers of one city, use `contains`:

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

Reading a saved geography preserves its declarations. Regenerate the map
from the Census archives to get the boundary cuts. A failure rate per
segment gives more failures along a road split into more segments. Use a
rate per unit of length if exposure should follow distance. To get fewer
segments, [join them](#join-road-segments) when you generate the map. If you
combine adjacent pieces yourself, keep every change in `attrs.metros`. Copying
the first piece’s list onto a longer road can exclude the entire road from cuts.

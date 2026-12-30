# NetLab-TopoGen

NetLab-TopoGen generates network models. A recipe is an ordered list of steps
in Python, and each step takes a model and returns the next one. The built-in
steps place sites in cities, connect them over physical routes, generate
traffic, size the links for it, and fill the sites with devices, optics and
ports. You can add steps of your own.

The result is a validated
[NetLab-Model](https://github.com/networmix/NetLab-Model/blob/v0.5.0/README.md)
model, which you can save as YAML and analyse with
[NetLab](https://github.com/networmix/NetLab/blob/v0.12.0/README.md). A recipe
is useful when the network is too large to write by hand, or when you want to
build it again with other parameters.

## Install

NetLab-TopoGen needs Python 3.11 or later.

```bash
python -m pip install netlab-topogen
```

Install `'netlab-topogen[geography]'` to generate geography from US Census
data or to generate traffic with `gravity` or `random_hose`.

## Build your first network

This recipe starts from a map with two cities, A and B, joined by a fibre
route `ab`. It puts a point of presence (PoP) in each city and a data centre
in A, then connects them with links of 100 Gb/s.

```text
A/dc ----- A/pop[1] ================= B/pop[1]
    local cable         corridor ab
      100 Gb/s           100 Gb/s
```

In an empty directory, save the recipe as `build.py` and run
`python build.py`.

```python
from pathlib import Path

from netlab_model import build_model, model_document, write_model
from netlab_topogen import run, site_links, sites

geography = build_model({
    "physical": {
        "A": {"attrs.kind": "metro"},
        "B": {"attrs.kind": "metro"},
        "X": {},
        "access": {"ends": ["A", "X"], "length": 0.125, "attrs.kind": "access"},
        "road": {"ends": ["X", "B"], "length": 30, "attrs.kind": "segment"},
        "ab": {"segments": ["access", "road"]},
    }
})
model, record = run(
    [
        {"sites": {"pops": 1, "dc_at": ["A"]}},
        {"site_links": {"intra_metro": 100, "dc_to_pop": 100, "inter_metro_corridor": 100}},
    ],
    steps={"sites": sites, "site_links": site_links},
    start=geography,
)

Path("network.yaml").write_text(write_model(model), encoding="utf-8")
for link in model_document(model)["network"]["links"].values():
    a, b = (end.removeprefix("/") for end in link["ends"])
    print(f"{a} -- {b}  {link['capacity']} Gb/s  metric {link['metric']}")
```

It prints the two links of the new network:

```text
A/dc -- A/pop[1]  100 Gb/s  metric 1
A/pop[1] -- B/pop[1]  100 Gb/s  metric 31
```

A link's routing metric is the length of its route in kilometres, rounded up
to a whole number and at least 1. The corridor consists of an access fibre of
0.125 km and a road segment of 30 km, so its metric is 31.

The script also writes the model to `network.yaml`. Besides the sites and the
links, the file keeps the physical routes, and the `via` of each link names
the cable or corridor that it uses. A failure of a road segment therefore
takes down every link that runs over it. The returned `record` lists the
steps with their parameters and the SHA-256 digests of their input and output
models, which lets you check later how a model was made.

## Compare designs

A recipe can produce several variants of one network. In the
[shared-duct example](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/docs/shared-duct.md),
DC1 sends 80 Gb/s to DC2 over two equal paths, but both fibres leave DC1 in
the same duct. A custom step writes three designs: the original one with
links of 100 Gb/s, one with links of 200 Gb/s, and one that takes the second
fibre out of the duct. When the duct is cut, the first two lose both paths and
deliver nothing. The third loses one path and, once routing has converged,
delivers all 80 Gb/s over the other.

## Documentation

- [Geography](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/docs/geography.md):
  reading a saved map, or generating cities and road corridors from US Census
  archives.
- [Recipes](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/docs/recipes.md):
  all the built-in steps, including
  [traffic](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/docs/recipes.md#generate-or-replay-traffic)
  and [site wiring](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/docs/recipes.md#wire-a-sized-site-network),
  and how to
  [write a step or continue a recipe](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/docs/recipes.md#model-recipes).

## Development

From the root of a clone, create an environment and run the checks:

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -c dev/requirements-ci.txt -e '.[dev]'
make check-ci
```

`dev/requirements-ci.txt` names the NetLab-Model release that CI uses. If the
environment already holds another build with the same version number, pip
keeps it, so reinstall the release:

```bash
python -m pip install --force-reinstall --no-deps -r dev/requirements-ci.txt
```

The script `.superset/workspace.sh` does the same work: `setup` creates the
environment, with Python 3.11 to 3.14, and `check` runs the checks.

Two groups of tests are skipped unless you provide what they need. The tests
that solve generated models need `ngraph>=0.30.0,<0.31`. The national Census
tests need `TOPOGEN_CENSUS_DATA` set to a directory that holds the
[three ZIP files](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/docs/geography.md#download-the-geographic-data)
and a file `SHA256SUMS` with the digest and name of each, one per line.

[Changelog](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/CHANGELOG.md) ·
[Roadmap](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/docs/roadmap.md) ·
[MIT license](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/LICENSE)


## Read a list of links

`read_links(data, format="csv")` takes UTF-8 bytes or text and returns a model
draft in `LinkList.document`. Each CSV link row has a source, a target and
an optional capacity. The optional header is `source,target` or
`source,target,capacity`. It fixes the interpretation of the columns, including
for a node named `link` or `node`. With whitespace-separated text
(`format="text"`), use `node NYC 40 -74` to state coordinates and `link A B 10` to mark a link
explicitly when the row would be ambiguous. Headerless CSV also accepts these
row prefixes, with commas between fields.

For undirected `format="gml"`, a node takes its label or its ID and can state
`Latitude` and `Longitude`. `LinkSpeedRaw` gives bits per second. The draft
uses Gb/s, as do the CSV and text inputs. The reader refuses rates that
cannot be represented exactly by a model number.

A supplied `places` mapping gives coordinates by exact node name where the
file gives none. Each `MissingMeasurement` in `LinkList.missing` gives the
input line of an absent capacity or coordinate pair. Complete missing capacities
before building the model. An invalid row raises `LinkImportError` with its
input line.

Omit `format` to detect the format and read the selected name from
`LinkList.format`. Each `PlaceGroup` in `LinkList.places` gives the sorted names
of its nodes and their spherical centre in `center` as `(latitude, longitude)`.
Nodes at most `near_km` apart by great-circle distance join the same group. The default is
30 km. If A is near B and B is near C, all three join the same group. Nodes
without coordinates appear in `missing`. If a group's mean direction vanishes,
its `center` is `None`.

# NetLab-TopoGen

**How do you turn two cities and a fibre route into a network model?**
NetLab-TopoGen runs Python recipes that place sites and connect them over
physical routes in a validated NetLab model.

```text
A/dc ----- A/pop[1] ================= B/pop[1]
    local cable         corridor ab
      100 Gb/s           100 Gb/s
```

The recipe below puts a point of presence (PoP) in each city and a data centre
in A. It generates two 100 Gb/s links. The 30.125 km corridor gets routing
metric 31 and the local cable gets metric 1.

## Install

Use Python 3.11 or later.

```bash
python -m pip install netlab-topogen
```

## Build your first network

In an empty directory, save this as `build.py`. The two built-in steps use
only the base installation.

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

Run `python build.py`.

```text
A/dc -- A/pop[1]  100 Gb/s  metric 1
A/pop[1] -- B/pop[1]  100 Gb/s  metric 31
```

`network.yaml` contains the sites, their links and the physical routes. Each
link's `via` names its carrier. Open `ab` under `physical` to see the access fibre
and road segment that make up the corridor. The metric is a routing cost.
The generator rounds each carrier's length in kilometres up to an integer,
with a minimum of 1. For each step, the returned `record` gives SHA-256
digests of the input and output models and any input files.

## Compare two routes between data centres

DC1 sends 80 Gb/s to DC2 over two equal-cost paths, one through each PoP.
With an even traffic split, each path carries 40 Gb/s. Either path alone can
carry all 80 Gb/s after routing converges. If both fibres leave DC1 in the
same 3 km duct, one excavation can cut both paths.

| Design | Capacity per link | DC1 links disabled by the duct cut | Delivered after convergence |
|---|---:|---|---:|
| Shared duct | 100 Gb/s | To PoP1 and PoP2 | 0 Gb/s |
| Shared duct, upgraded links | 200 Gb/s | To PoP1 and PoP2 | 0 Gb/s |
| Separate route to PoP2 | 100 Gb/s | To PoP1 | 80 Gb/s |

Generate the three models and inspect the failed links in the
[shared-duct example](https://github.com/networmix/NetLab-TopoGen/blob/c798c1b6536836fee04c16e50610da367632b4ec/docs/shared-duct.md).
To change the offered traffic for the same duct cut, vary the `fit` question's
scale on the prepared separated design.

## Build a larger model

- [Read saved geography or generate corridors from US Census archives](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/docs/geography.md).
  Install `netlab-topogen[geography]` for Census geography or gravity and hose traffic models.
- [Generate traffic and size links](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/docs/recipes.md#generate-or-replay-traffic),
  then [wire site designs](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/docs/recipes.md#wire-a-sized-site-network)
  and add equipment, ports and line cards.
- [Write a custom step or continue an existing recipe](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/docs/recipes.md#model-recipes).

[NetLab-Model](https://github.com/networmix/NetLab-Model/blob/v0.3.0/README.md)
defines the model format and validates the documents TopoGen builds.
[NetLab](https://github.com/networmix/NetLab/blob/v0.8.0/README.md)
runs questions about traffic placement, failures and recovery on those models.

## Development

To verify the pinned Model revision, use Git and start from the root of this
checkout without an existing `venv` directory.

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -c dev/requirements-ci.txt -e '.[dev]'
make check-ci
```

In a reused development environment, pip can keep a previously installed Model
build with the same version. With that environment active, refresh Model from
this checkout and check the installed dependencies.

```bash
python -m pip install --force-reinstall --no-deps -r dev/requirements-ci.txt &&
python -m pip check
```

Set `TOPOGEN_CENSUS_DATA` to the directory holding the
[three ZIP files](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/docs/geography.md#download-the-geographic-data)
and a `SHA256SUMS` file with one digest and filename per line to include the
national Census tests. The solver checks for wire and circuit capacities
require `ngraph>=0.28.0,<0.29`.

In Superset, run `bash .superset/workspace.sh setup` to install the development
environment. The Run button runs the checks.

[Changelog](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/CHANGELOG.md) ·
[Roadmap](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/docs/roadmap.md) ·
[MIT license](https://github.com/networmix/NetLab-TopoGen/blob/v0.9.0/LICENSE)

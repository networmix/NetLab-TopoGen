# Compare routes that share a duct

DC1 sends 80 Gb/s to DC2 through two points of presence. Each link has a
capacity of 100 Gb/s and metric 1. The two fibres that leave DC1 share a duct,
and this page compares three designs by what a cut of that duct disables.

```text
          PoP1
       a /    \ c
      DC1      DC2
       b \    / d
          PoP2
```

With equal-cost multipath forwarding (ECMP) and an even split, each path carries
40 Gb/s. If only link `a` fails, the path through PoP2 can carry all 80 Gb/s
once routing has converged. Links `a` and `b`, however, share the first 3 km out
of DC1, and a cut there removes both paths at once.

## Describe the physical routes

Save this model as `diamond.yaml`. Links `a` and `b` run over the routes
`to-north` and `to-south`, which both have `duct` among their `segments`. The
carrier `bypass` is a separate route from DC1 to PoP2 that no link uses yet.

```yaml
physical:
  DC1: {}
  Junction: {}
  PoP1: {}
  PoP2: {}
  DC2: {}
  duct: {ends: [DC1, Junction], length: 3}
  north: {ends: [Junction, PoP1], length: 17}
  south: {ends: [Junction, PoP2], length: 22}
  to-north: {segments: [duct, north]}
  to-south: {segments: [duct, south]}
  bypass: {ends: [DC1, PoP2], length: 28}
  from-north: {ends: [PoP1, DC2], length: 50}
  from-south: {ends: [PoP2, DC2], length: 45}
network:
  nodes:
    DC1: {location: DC1}
    PoP1: {location: PoP1}
    PoP2: {location: PoP2}
    DC2: {location: DC2}
  links:
    a: {ends: [DC1, PoP1], capacity: 100, metric: 1, via: to-north}
    b: {ends: [DC1, PoP2], capacity: 100, metric: 1, via: to-south}
    c: {ends: [PoP1, DC2], capacity: 100, metric: 1, via: from-north}
    d: {ends: [PoP2, DC2], capacity: 100, metric: 1, via: from-south}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths, admission: none}}
demands:
  sync: {source: DC1, destination: DC2, rate: 80}
failures:
  excavation: {physical: duct, any: 1}
questions:
  fit: {type: placement, demands: sync, failures: excavation, max_loss: 0}
```

The links and their equal metrics are written by hand here. The built-in
`site_links` step, used in the
[first recipe](../README.md#build-your-first-network), would derive the metrics
from the physical lengths.

## Generate and inspect the variants

Save this script as `compare.py` in the same directory and run
`python compare.py`. Its [custom step](recipes.md#model-recipes) `redesign` sets
the capacity of all links and the carrier of link `b`. For each design the script
writes the model to a file and asks NetLab-Model which links the excavation
disables. It then takes the `separated` design and changes the scale of its
question, which is the subject of the last section.

```python
from pathlib import Path

from netlab_model import ask, build_model, model_document, read_model, write_model
from netlab_topogen import Step, run


def redesign(model, /, *, capacity, carrier):
    document = model_document(model)
    links = document["network"]["links"]
    for link in links.values():
        link["capacity"] = capacity
    links["b"]["via"] = carrier
    return build_model(document)


base = read_model("diamond.yaml")
step = Step(redesign, reads=("network.links",), writes=("network.links",))
for name, capacity, carrier in [
    ("shared", 100, "to-south"),
    ("upgraded", 200, "to-south"),
    ("separated", 100, "bypass"),
]:
    model, _ = run(
        [{"redesign": {"capacity": capacity, "carrier": carrier}}],
        steps={"redesign": step},
        start=base,
    )
    if name == "separated":
        separated = model
    Path(f"{name}.yaml").write_text(write_model(model), encoding="utf-8")
    cases = ask(model, "fit").studies[0].cases
    (failed,) = (
        sorted(model.links.address(cases.links.targets_at(i)))
        for i, cause in enumerate(cases.causes)
        if cause
    )
    print(f"{name}: {capacity} Gb/s per link, duct cut disables {', '.join(failed)}")


def set_scale(model, /, *, scale):
    document = model_document(model)
    document["questions"]["fit"]["scale"] = scale
    return build_model(document)


question_steps = {
    "set_scale": Step(
        set_scale, reads=("questions.fit",), writes=("questions.fit.scale",)
    )
}
for scale in (1, 1.5, 1):
    changed, _ = run(
        [{"set_scale": {"scale": scale}}], steps=question_steps, start=separated
    )
    (offer,) = ask(changed, "fit").pairs.demand_units(1)
    print(f"fit at scale {scale:g}: {offer} Gb/s offered")
```

The script prints:

```text
shared: 100 Gb/s per link, duct cut disables a, b
upgraded: 200 Gb/s per link, duct cut disables a, b
separated: 100 Gb/s per link, duct cut disables a
fit at scale 1: 80 Gb/s offered
fit at scale 1.5: 120 Gb/s offered
fit at scale 1: 80 Gb/s offered
```

More capacity does not help against the cut: in `shared.yaml` and
`upgraded.yaml` both paths are gone and nothing is delivered. In
`separated.yaml`, links `b` and `d` survive and can carry the full 80 Gb/s once
routing has converged.

## Revisit the question on the separated design

The last loop of the script asks the question at two scales, always starting
from the same `separated` model, so the design is not generated again. At scale
1.5 the offer of 120 Gb/s is more than the 100 Gb/s path that the duct cut
leaves.

The script stops at the prepared question: `ask` gives the offered traffic and
the failure cases, but not what is delivered. To calculate that, pass the
`changed` model to
[NetLab](https://github.com/networmix/NetLab/blob/v0.12.0/README.md).

Each call to `run` returns a record of its own steps only. The original file and
its bytes are kept in `base.sources`, whereas errors about a generated model point
into the maps that the step returned. After a change to the source file, to a
design parameter or to the design step, generate the design again before you ask
about it.

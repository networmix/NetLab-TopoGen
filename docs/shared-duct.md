# Compare routes that share a duct

DC1 sends 80 Gb/s to DC2 through two points of presence. Each link has
capacity 100 Gb/s and metric 1.

```text
          PoP1
       a /    \ c
      DC1      DC2
       b \    / d
          PoP2
```

With equal-cost multipath forwarding (ECMP) and traffic that splits evenly,
each path carries 40 Gb/s. If only link `a` fails, the path through PoP2 can
carry all 80 Gb/s once routing converges. But `a` and `b` share the first 3 km
out of DC1. Cutting that duct removes both paths.

## Describe the physical routes

Save this as `diamond.yaml`. The two outgoing links' `via` routes both
list `duct` in their `segments`. `bypass` is a separate route to PoP2.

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

Here the four links and their equal metrics are specified directly. The
built-in `site_links` step in the [first recipe](../README.md#build-your-first-network)
derives metrics from physical lengths.

## Generate and inspect the variants

Save this as `compare.py` and run `python compare.py` in the same directory.
A [custom recipe step](recipes.md#model-recipes) sets the capacity and the
carrier of link `b`. NetLab-Model resolves the excavation into the set of
failed links for each generated model.

After generating the variants, the script keeps its `separated` model and
asks about a larger offer under the same duct cut.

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

```text
shared: 100 Gb/s per link, duct cut disables a, b
upgraded: 200 Gb/s per link, duct cut disables a, b
separated: 100 Gb/s per link, duct cut disables a
fit at scale 1: 80 Gb/s offered
fit at scale 1.5: 120 Gb/s offered
fit at scale 1: 80 Gb/s offered
```

From those failed links, steady-state delivery after the excavation is
0 Gb/s in `shared.yaml` and `upgraded.yaml`. In `separated.yaml`, links
`b` and `d` survive and can carry the full 80 Gb/s after convergence.

## Revisit the question on the separated design

The 120 Gb/s offer tests the single 100 Gb/s path left after the duct cut.
Each question run starts from the same validated `separated` model in this
process. The step changes only the question's scale. `ask` prepares the
offer and the failure cases. The script reads the offer in whole Gb/s.
To compute delivered traffic for an offer, pass that iteration's
`changed` model to
[NetLab](https://github.com/networmix/NetLab/blob/v0.10.0/README.md).

Each call to `run` returns its own record of the steps it ran.
`base.sources` identifies the original file and records its bytes. Models
built from the steps' mappings have locations in those mappings. If you
change the source file, design parameters or design step, prepare the
variant again before asking about that design.

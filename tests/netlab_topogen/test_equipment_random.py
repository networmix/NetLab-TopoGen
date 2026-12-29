"""Equip small random networks and compare them with what the maps ask for.

The networks write ends, optics and platforms in the many forms that the model
accepts. This file works out the expected equipment from the tables of the model
and does not read the document that the step writes.
"""

import json
from collections import Counter
from copy import deepcopy
from math import ceil
from random import Random

from netlab_model import (
    Refused,
    build_model,
    installed_equipment,
    model_document,
    view_digest,
)

from netlab_topogen import equipment, run

_SEEDS = range(200)
_SIZES = {"O": 800, "Q": 400, "M": 800}
_COMPONENTS = {
    **{name: {"attrs.capacity": size} for name, size in _SIZES.items()},
    **{name: {} for name in ("Box", "Big")},
}
_VARS = {
    "n": 3,
    "optic": {"component": "M", "count": 3},
    "part": "O",
    "a": "A",
    "box": "Box",
}
_LATER = {"n": 5, "optic": {"component": "M", "count": 5}, "part": "Q"}
_ROLES = {"A": "a", "B": "b", "T/A": "a", "T/B": "b", "F": "b"}
_PAIRS = ("a->b", "b->a", "a->a", "b->b")


class _Network:
    """A random network in the root, in a site `X`, or as the design of two sites."""

    def __init__(self, seed):
        self.random = Random(seed)
        self.pick = self.random.choice
        # The step may refuse to change the optics at devices of these roles.
        self.fixed = set()
        self.sites = self.pick([[""], ["X/"], ["X/"], ["P/", "R/"]])
        nodes = {name: self.device(name) for name in ("A", "B")}
        nodes["T"] = {"nodes": {name: self.device(f"T/{name}") for name in "AB"}}
        nodes["F"] = {"count": 2, **self.device("F")}
        links = {}
        for number in range(self.random.randint(1, 3)):
            link = self.link()
            if "expand" not in link and self.random.random() < 0.2:
                links[f"held{number}"] = {"ends": link["ends"], "links": {"f": link}}
            else:
                links[f"f{number}"] = link
        network = {"nodes": nodes, "links": links}
        self.document = {
            "components": deepcopy(_COMPONENTS),
            "rules": [self.rule() for _ in range(self.pick([0, 0, 1, 2]))],
        }
        if self.sites == [""]:
            self.document["network"] = network
        elif self.sites == ["X/"]:
            # The root has a device with the name of one in the site.
            self.document["network"] = {"nodes": {"X": network, "A": {}}}
        else:
            self.document["blueprints"] = {"pod": network}
            copies = {name: {"blueprint": "pod"} for name in "PR"}
            self.document["network"] = {"nodes": copies}
        text = json.dumps(self.document)
        self.document["vars"] = deepcopy(
            {name: value for name, value in _VARS.items() if f'"${name}' in text}
        )

    def device(self, name):
        hardware = self.pick(
            [
                *[None] * 4,
                {"component": "Box", "count": 1},
                {"component": "$box"},
                {"component": "Box", "default_optic": "O"},
                {"component": "Box", "default_optic": "$part"},
                {"component": "Box", "default_optic": "$part"},
            ]
        )
        device = {"attrs.role": _ROLES[name]}
        return {**device, "hardware": hardware} if hardware else device

    def name(self, device):
        names = [device, device]
        if len(self.sites) == 1:
            names.append(f"/{self.sites[0]}{device}")
        if device == "A":
            names.append("$a")
        return self.pick(names)

    def end(self, device):
        name = self.name(device)
        role = _ROLES[device.partition("[")[0]]
        selector = {"nodes": name, "match": {"attrs.role": role}}
        return self.pick([name, name, name, name, [name], selector, selector])

    def optic(self):
        return deepcopy(
            self.pick(
                [
                    {"component": "O", "count": 2},
                    {"component": "O"},
                    {"component": "Q", "count": 2},
                    {"component": "M", "count": "$n"},
                    {"component": "$part", "count": 2},
                    "$optic",
                ]
            )
        )

    def link(self):
        link = {"capacity": self.pick([800, 1600]), "attrs.kind": "fabric"}
        first, second = self.random.sample(["A", "B", "T/A", "T/B", "F[1]"], 2)
        ends = [self.end(first), self.end(second)]
        form = self.pick(["pair", "pair", "pair", "family", "expand"])
        if form == "family":
            first = second = "F"
            ends = ["F", "F"]
        elif form == "expand":
            first, second = "F[$k]", self.pick(["A", "B", "T/A"])
            link["expand"] = {"vars": [{"k": [1, 2]}]}
            ends = [self.name(first), self.end(second)]
        link["ends"] = self.random.sample(ends, 2)
        one, other = self.random.sample([first, second], 2)
        form = self.pick(["none", "none", "both", "one", "one", "each", "any"])
        optics = {
            "none": None,
            "both": self.optic(),
            "one": {self.name(one): self.optic()},
            "each": {self.name(one): self.optic(), self.name(other): self.optic()},
            "any": {"*": self.optic()},
        }[form]
        if not optics:
            return link
        roles = [_ROLES[device.partition("[")[0]] for device in (one, other)]
        named = not any(isinstance(end, dict) for end in ends)
        if form == "any" or (form == "both" and not named):
            self.fixed.update(roles)
        elif form == "one" and not named:
            # Only the end without a key can lack a name for it.
            self.fixed.add(roles[1])
        return {**link, "hardware": optics}

    def rule(self):
        if self.random.random() < 0.3:
            keys = ["*", "*/A", "A", "B", "T/A", "X/A", "/X/A"]
            hardware = {self.pick(keys): self.optic()}
            self.fixed.update("ab")
            links = self.pick(
                ["**", {"links": "**", "match": {"capacity": 1600}}, "**/f0"]
            )
            return {"links": links, "set": {"hardware": hardware}}
        nodes = [
            self.pick(
                [
                    f"/{self.pick(self.sites)}{self.pick(['A', 'B', 'T/A'])}",
                    {"nodes": "**", "match": {"attrs.role": self.pick("ab")}},
                ]
            )
            for _ in range(self.random.randint(1, 2))
        ]
        hardware = self.pick(
            [
                {"component": "Box", "count": 1},
                {"component": "Box", "count": 1},
                {"component": "$box"},
                {"default_optic": "$part"},
            ]
        )
        return {"nodes": nodes, "set": {"hardware": hardware}}

    def maps(self):
        fabric = {
            pair: self.pick("OOQ") for pair in _PAIRS if self.random.random() < 0.6
        }
        platforms = {role: "Box" for role in "ab" if self.random.random() < 0.3}
        return {
            "fabric_optics": fabric,
            "platforms": platforms,
            "unused_names": "allow",
        }


def _equipment(model):
    """The component and number at each device, and at each end of a link."""
    return {
        (
            None if use.link is None else model.links.identity(use.link),
            model.nodes.addresses[use.node],
        ): (model.components.addresses[use.component], use.count)
        for use in installed_equipment(model)
    }


def _asked(model, maps):
    """The equipment that the maps ask for, whatever is installed."""
    nodes, links = model.nodes, model.links
    table = nodes.effective("attrs.role").value.decode(range(len(nodes)))
    roles = dict(zip(nodes.addresses, table, strict=True))
    asked = {
        (None, node): (maps["platforms"][role], 1)
        for node, role in roles.items()
        if role in ("a", "b") and role in maps["platforms"]
    }
    columns = ("forwards", "end_a", "end_b", "capacity")
    rows = [links.effective(name).value.decode(range(len(links))) for name in columns]
    for row, (forwards, a, b, capacity) in enumerate(zip(*rows, strict=True)):
        for end, peer in ((a, b), (b, a)) if forwards else ():
            optic = maps["fabric_optics"].get(f"{roles[end]}->{roles[peer]}")
            if optic:
                use = optic, ceil(capacity / _SIZES[optic])
                asked[links.identity(row), end] = use
    return asked


def _later(model):
    """The equipment after the variables change, or None if the model refuses that."""
    names = model_document(model).get("vars", {})
    changed = {name: value for name, value in _LATER.items() if name in names}
    try:
        return _equipment(model.with_vars(changed))
    except Refused:
        return None


def _mistakes(before, once, again, asked):
    """What the step did wrong."""
    old, new = _equipment(before), _equipment(once)
    kept = {key: use for key, use in old.items() if key not in asked}
    if any(new.get(key) != use for key, use in {**kept, **asked}.items()):
        yield "equipment"
    if model_document(again) != model_document(once):
        yield "document of the second step"
    if view_digest(again) != view_digest(once):
        yield "digest of the second step"
    # An end that needed no other optics still follows the variables that it read.
    old_later, new_later = _later(before), _later(once)
    if old_later is not None and new_later is not None:
        for key, use in old.items():
            settled = key[0] is not None and asked.get(key, use) == use
            if settled and new_later.get(key) != old_later.get(key):
                yield f"variables at {key}"


def _outcome(network, maps):
    """What the step did wrong with one network, or how the network ended."""
    try:
        before = build_model(network.document)
    except Refused:
        return "not a model", []
    step, steps = [{"equipment": maps}], {"equipment": equipment}
    try:
        once, _ = run(step, start=before, steps=steps)
    except ValueError as error:
        allowed = any(pair[0] in network.fixed for pair in maps["fabric_optics"])
        return "refused", [] if allowed else [f"refused: {error}"]
    again, _ = run(step, start=once, steps=steps)
    return "equipped", list(_mistakes(before, once, again, _asked(before, maps)))


def test_random_networks_get_the_equipment_of_the_maps():
    mistakes, ended = {}, Counter()
    for seed in _SEEDS:
        network = _Network(seed)
        try:
            how, found = _outcome(network, network.maps())
        except Exception as error:
            raise AssertionError(f"seed {seed}") from error
        ended[how] += 1
        if found:
            mistakes[seed] = found
    assert not mistakes
    # The networks must not become ones that the model or the step mostly refuses.
    assert ended["equipped"] > len(_SEEDS) / 2
    assert ended["refused"]

"""Model guarantees required by recipes that share a built start."""

import numpy as np
import pytest
from netlab_model import Place, Refused, build_model, model_document, read_document

from netlab_topogen import RecipePosition, Step, run, wiring

COLLISION = b"""\
physical:
  t: {ends: [h/P, h/Q]}
  h:
    physical:
      P: {}
      Q: {}
      s: {ends: [P, Q], segments: [/t]}
      r: {count: 1, ends: [P, Q]}
      r[01]: {segments: [s]}
      r[1]: {segments: [/h/s]}
"""
COLLISION_PLACES = (
    Place("collision.yml", 9, 25, ("physical", "h", "physical", "r[01]", "segments")),
    Place("collision.yml", 10, 24, ("physical", "h", "physical", "r[1]", "segments")),
)


@pytest.mark.filterwarnings(
    "ignore:Setting the (dtype|shape) on a NumPy array:DeprecationWarning"
)
@pytest.mark.parametrize("edit", ["dtype", "shape"])
@pytest.mark.parametrize("abort", [False, True])
def test_array_metadata_edits_leave_shared_wiring_and_failure_pools_intact(edit, abort):
    start = build_model(
        {
            "network": {
                "nodes": {name: {"attrs.role": "pop"} for name in "AB"},
                "links": {
                    "ab": {
                        "ends": ["A", "B"],
                        "capacity": 10,
                        "attrs.kind": "inter_metro_corridor",
                    },
                },
            },
            "physical": {
                "A": {},
                "B": {},
                "road": {"ends": ["A", "B"], "length": 10, "attrs.kind": "segment"},
            },
        }
    )

    def edit_arrays(model):
        for table, field in ((model.links, "capacity"), (model.physical, "length")):
            array = table.effective(field).value.ints
            assert not array.flags.writeable
            if edit == "dtype":
                array.dtype = np.float64
            else:
                array.shape = (1, array.size)
        if abort:
            raise RuntimeError("step aborted")
        return model

    steps = {"touch": Step(edit_arrays), "wiring": wiring}
    if abort:
        with pytest.raises(RuntimeError) as caught:
            run([{"touch": {}}], steps=steps, start=start)
        assert str(caught.value) == "step aborted"
        assert caught.value.recipe_position == RecipePosition(0, "touch")
    else:
        unchanged, (entry,) = run([{"touch": {}}], steps=steps, start=start)
        assert unchanged is start
        assert entry["input_digest"] == entry["output_digest"]
        assert entry["failure_pools"]["segment_length"] == 10
    result, (entry,) = run([{"wiring": {}}], steps=steps, start=start)
    assert (
        model_document(result)["network"]["links"]["ab"]["links"]["w01"]["capacity"]
        == 10
    )
    assert entry["failure_pools"]["segment_length"] == 10


@pytest.mark.parametrize("writes", [(), ("physical",)], ids=["forbidden", "allowed"])
def test_unwritable_step_result_is_refused_before_it_can_be_returned(writes):
    returned = []

    def emit(_start):
        result = build_model(read_document(COLLISION, name="collision.yml"))
        returned.append(True)
        return result

    with pytest.raises(Refused) as caught:
        run([{"emit": {}}], steps={"emit": Step(emit, writes=writes)})
    assert caught.value.recipe_position == RecipePosition(0, "emit")
    assert caught.value.__notes__ == ["recipe[0]['emit']"]
    assert (
        tuple(p for issue in caught.value.refusals for p in issue.places)
        == COLLISION_PLACES
    )
    assert returned == []


def test_unwritable_start_is_refused_before_an_empty_recipe_is_advanced():
    advanced = []

    def empty():
        advanced.append(True)
        yield from ()

    valid = COLLISION.replace(b"      r[1]: {segments: [/h/s]}\n", b"")
    start = build_model(read_document(valid, name="collision.yml"))
    assert run(empty(), steps={}, start=start) == (start, [])
    assert advanced == [True]
    advanced.clear()

    with pytest.raises(Refused) as caught:
        run(
            empty(),
            steps={},
            start=build_model(read_document(COLLISION, name="collision.yml")),
        )
    assert (
        tuple(p for issue in caught.value.refusals for p in issue.places)
        == COLLISION_PLACES
    )
    assert advanced == []

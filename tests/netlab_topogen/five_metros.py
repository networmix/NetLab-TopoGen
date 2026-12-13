"""The model inputs for the five-metro wiring and equipment contracts."""

from netlab_model import build_model

from netlab_topogen import run, site_links, sites

METROS = "ABCDE"
BUILT_METROS = "ABC"
CORRIDORS = dict(
    zip(("AB", "AC", "AD", "AE", "BC", "BD", "CE", "DE"), range(40, 48), strict=True)
)


def five_metro_sites():
    # Five two-PoP metros, DCs at A/B/C, eight corridors including D–E.
    physical = {name: {"attrs": {"kind": "metro", "radius": 10}} for name in METROS}
    for (a, b), length in CORRIDORS.items():
        physical[f"road-{a}{b}"] = {
            "ends": [a, b],
            "length": length,
            "attrs": {"kind": "segment"},
        }
        physical[f"route-{a}{b}"] = {"segments": [f"road-{a}{b}"]}
    return run(
        [
            {"sites": {"pops": 2, "dc_at": list(BUILT_METROS)}},
            {
                "site_links": {
                    "intra_metro": 3200,
                    "dc_to_pop": 3201,
                    "inter_metro_corridor": 3202,
                }
            },
        ],
        steps={"sites": sites, "site_links": site_links},
        start=build_model({"physical": physical}),
    )

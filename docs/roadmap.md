# Roadmap

This page is for maintainers. It is the product's rolling roadmap and the only place that records planned and
deferred work and its state. The user documentation describes what the product does today; nothing on this page is
available until its row says so.

## Status values

**Contract**

- `pending`: the item needs a reviewed design before work starts; the link names the current source.
- `ready`: the linked design holds a reviewed contract for the item.
- `not needed`: the Work cell states the change completely.
- `—`: delivered before this roadmap; the code and user documentation define the behaviour.

**Implementation**

- `planned`: none of the item is in the product.
- `partly implemented`: part of it is; the evidence names which part.
- `implemented`: the item is in the product.

## Maintaining the roadmap

- One row per planned item. IDs never change and are never reused; a split gets new IDs and the old one leaves the
  table. A need in another repository is written `<repository>:<ID>`.
- A row changes in the commit that changes its item: its scope, its needs, its contract or its implementation. Its
  evidence names in-repository witnesses (tests, documents, reports); a row never names the commit that changes it.
- An implemented row may leave the table once a release has shipped it and no row needs it; the repository's changelog
  or its dated history reports keep it.
- Status words live only on this page. Designs state requirements; the changelog or the dated history reports say what
  shipped.
  When this page and a design disagree on order or needs, this page wins; on behaviour, the design wins.
- The page records product facts, not how the work is run: an effort's plans, reviews and CI results stay in its own
  records.
- An item moves from Deferred to Planned on the maintainer's decision, and gets its ID then.

## Planned

| ID | Work | Needs | Contract | Implementation | Evidence |
|---|---|---|---|---|---|
| RECIPE-RUN | Run named steps over built NetLab-Model models. Record canonical document digests and the digests of captured input bytes. Continue from a built model. Identify the failing entry by position and name. | – | ready | implemented | [Recipe API](recipes.md#model-recipes), [runner tests](../tests/netlab_topogen/test_recipe.py) |
| WIRE-SPLIT | Split each direction's whole link budget among distinct text wire names, with the remainder assigned in name order. | – | ready | implemented | [Split API](recipes.md#split-a-wire-budget), [split tests](../tests/netlab_topogen/test_split.py) |
| RECIPE-GEOGRAPHY | Read places, highway segments, access fibres and corridors in a recipe and check that the geography and recipe use the same length unit. | RECIPE-RUN | ready | implemented | [Geography recipe](geography.md#read-a-geography-file), [geography tests](../tests/netlab_topogen/test_geography.py) |
| CENSUS-GEOGRAPHY | Generate reusable Census geography in the model length unit, including metro ring radii. Read CLI settings with located duplicate-key refusal. | RECIPE-GEOGRAPHY | ready | implemented | [Census recipe](geography.md#generate-geography-from-census-data), [Census tests](../tests/netlab_topogen/test_census_geography.py) |
| CENSUS-METRO-MARKS | Divide highway segments and access fibres at metro boundaries and list the metros containing each piece (`attrs.metros`), so a failure law can leave metro roads out with an ordinary selector. | CENSUS-GEOGRAPHY | not needed | implemented | [Census recipe](geography.md#generate-geography-from-census-data), [Census tests](../tests/netlab_topogen/test_census_geography.py) |
| CENSUS-JOIN | On an explicit length limit, join road segments that meet at a junction without coordinates and lie in the same metros. Keep corridor lengths, metro lengths and located places, and document which failure laws change. | CENSUS-METRO-MARKS | not needed | implemented | [Joining](geography.md#join-road-segments), [Census tests](../tests/netlab_topogen/test_census_geography.py) |
| RECIPE-SITES | Generate PoPs and data centres with same-named physical site places inside their tagged metros. | RECIPE-GEOGRAPHY | not needed | implemented | [Sites recipe](recipes.md#generate-sites), [sites tests](../tests/netlab_topogen/test_sites.py) |
| RECIPE-SITE-LINKS | Connect sites with stable names and positive recipe capacities. Derive integer metrics from metro cable arcs and corridor lengths. | RECIPE-SITES | not needed | implemented | [Site links recipe](recipes.md#connect-sites), [site links tests](../tests/netlab_topogen/test_site_links.py) |
| RECIPE-TRAFFIC | Generate `uniform`, `gravity` or `random_hose` demand matrices in model units, or reuse a frozen matrix. `gravity` and `random_hose` support hard same-metro exclusion. With `pair_sets`, write the generated demands as one set for each pair of data centres with positive traffic. | RECIPE-SITES | not needed | implemented | [Traffic recipe](recipes.md#generate-or-replay-traffic), [traffic tests](../tests/netlab_topogen/test_traffic.py) |
| RECIPE-SIZING | Provision plain site links from the selected traffic matrix before wiring. Without an explicit quantum, round fractional requirements up to a whole model unit. Divide the traffic by ECMP, or first evenly over the PoPs of the source city that have a shortest route between cities (`split_over_pops`). Require a written choice if a domain that carries the sized traffic has meshes or a routing other than Open/R and ECMP over all shortest paths, or if the domains divide this traffic in another way than sizing assumed. | RECIPE-SITE-LINKS, RECIPE-TRAFFIC | not needed | implemented | [Sizing recipe](recipes.md#size-site-links-from-traffic), [sizing tests](../tests/netlab_topogen/test_sizing.py) |
| RECIPE-AUGMENT | Multiply the capacity of chosen links after sizing and before wiring, keeping their route and metric. Record each raised link with its capacity before and after. | RECIPE-SIZING | not needed | implemented | [Augment recipe](recipes.md#raise-the-capacity-of-chosen-links), [augment tests](../tests/netlab_topogen/test_augment.py) |
| SITE-BLUEPRINTS | Package the `single_router`, `clos_l16_s4`, `dragonfly_a3_h2_g7`, `dragonfly_custom_g4` and `dc_region` blueprints as a NetLab-Model library. | – | not needed | implemented | [Site blueprints](recipes.md#site-blueprints), [tests](../tests/netlab_topogen/test_site_blueprints.py) |
| RECIPE-WIRING | Apply PoP and data-centre designs, pair edge devices and preserve each site link's budget exactly in both directions. Leave `units.resolution` as the model states it: NetGraph refuses a positive capacity below a fixed resolution, also what a circuit cut leaves of a wire. | RECIPE-SIZING, WIRE-SPLIT, SITE-BLUEPRINTS | not needed | implemented | [Wiring recipe](recipes.md#wire-a-sized-site-network), [resolution](recipes.md#model-recipes), [wiring tests](../tests/netlab_topogen/test_wiring.py) |
| RECIPE-EQUIPMENT | Assign platforms by role and fit both ends of each site wire from the component library. Replace the optics of a site design by role pair and count them again. Accept one table for several designs. | RECIPE-WIRING | not needed | implemented | [Equipment recipe](recipes.md#equip-a-wired-network), [equipment tests](../tests/netlab_topogen/test_equipment.py) |

## Deferred

Not scheduled. One entry per item: what it is, and why it is not scheduled or what would make it worth doing.

- **Sizing for a single route**: `sizing` divides traffic over all cheapest next hops, or with `split_over_pops: even`
  first equally over the PoPs of a city. It has no division for a network in which a demand takes one cheapest route,
  such as `routing: shortest_paths` with `multipath: false` and `parallel_edges: false`. Without `split_over_pops`
  such a recipe is refused. With `split_over_pops: ecmp`, two equal links that serve a demand of 100 get 65 each at
  the default `headroom`, the route takes one of them, and 65 of 100 arrive. A third value would size each link for
  the route that the solver selects, so the choice among equal routes must follow the same rule in both. Worth doing
  once a user sizes a network with such routing.
- **Tier of each generated device**: write `attrs.tier` beside the `attrs.role` that the packaged designs already set
  (`netlab_topogen/site_blueprints.yml`). NetLab's attribute convention defines it as an integer of at least 1, with
  tier 1 at the top, and its topology views return the value that a model declares. None of the packaged designs
  declares one. In `clos_l16_s4` the spines would be tier 1 and the leaves tier 2. The dragonfly designs also give
  their routers the role `leaf` but have no tiers, so the tier cannot follow from the role. Worth doing once a drawing
  or a report orders devices by tier; NetLab's page does not read the value yet.
- **Device groups of unequal size**: a user wants every site link to survive the loss of one device group. Wiring
  promises to visit every group before repeating one only for equal groups ([wires of a fixed
  capacity](recipes.md#wires-of-a-fixed-capacity)). With groups of one and three devices the cycle is `a[1], b[1],
  b[2], b[3]` (`_device_cycle` in `netlab_topogen/_wiring.py`). The first link of two lines then ends on `a[1]` and
  `b[1]`, but the second on `b[2]` and `b[3]` alone. Taking a device of the smaller group more often would break the
  even line count per device, so first decide which of the two matters more.
- **Augmentation that keeps earlier wiring**: add the wires of an augmented link after `wiring`, so that every earlier
  wire keeps its devices. Today `wiring` runs on the raised budgets, and with `wire_capacity` a larger budget can move
  wires of other links to other devices of the same site. For example, a site with the design `clos_l16_s4` has three
  links of two wires each. Doubling the first moves the second from leaves 3 and 4 to leaves 5 and 6, and the third
  from 5 and 6 to 7 and 8. Worth doing once users plan work on a network in service instead of comparing two designs.
- **Augmentation by an amount or to a minimum**: let an `augment` entry add a capacity or raise a link to a stated
  minimum. Today an entry has exactly `match` and `factor`, and the capacity that the factor multiplies is known only
  after `sizing`. An amount for a whole corridor first needs a rule that divides it among the corridor's links. Worth
  doing once a study states its upgrades as capacities instead of multiples.
- **Cities away from the main road network**: with the archives that the [documentation
  names](geography.md#download-the-geographic-data) and no overrides, `geography_from_census` builds the 57 US urban
  areas with the most land, but refuses 60. The 58th is McAllen, TX, 180 km from the largest connected road network,
  and `validation.max_metro_highway_distance` allows 10 km. A road passes 6 km from the city, but in a separate piece
  of 74 km: the archive has only primary roads (class `S1100`), they form 850 pieces, and the step keeps the largest
  (`_keep_largest_road_piece` in `netlab_topogen/_integrated_graph.py`). A limit of 200 km builds all 60, with a
  straight access fibre of 180 km to McAllen that no cut of a road segment takes down. There is no list of cities to
  skip. To get 60 cities without McAllen, name the 59th to the 61st, which are Dayton, Winston-Salem and Akron, in
  `clustering.override_metro_clusters`. The step takes them first and fills the other 57 places by land area. Two
  changes would help: a list of cities to skip, or a second road archive whose secondary roads (`S1200`) could join
  the pieces; this is untested. Worth doing once a study needs McAllen on its real roads, or has to leave out cities
  by name.
- **Release instructions**: the repository does not say how a version reaches PyPI. By
  `.github/workflows/publish.yml`, a published GitHub release uploads the package to PyPI. A manual run uploads to
  Test PyPI if `test_pypi` is set, and otherwise only builds and checks the package. Worth writing down when someone
  other than the maintainer makes a release, or together with the next change of the workflow.

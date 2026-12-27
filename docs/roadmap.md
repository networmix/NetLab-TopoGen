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
| CENSUS-CONNECTED | Build one connected corridor network from the national Census archives with no settings. Refuse ambiguous nearest vertices and shared metro anchors. With three or more metros it stays connected after the loss of any one corridor. | CENSUS-GEOGRAPHY | not needed | implemented | [Census recipe](geography.md#generate-geography-from-census-data), [corridor tests](../tests/test_corridor_discovery.py), [national test](../tests/netlab_topogen/test_census_national.py) |
| CENSUS-METRO-MARKS | Divide highway segments and access fibres at metro boundaries and list the metros containing each piece (`attrs.metros`), so a failure law can leave metro roads out with an ordinary selector. | CENSUS-GEOGRAPHY | not needed | implemented | [Census recipe](geography.md#generate-geography-from-census-data), [Census tests](../tests/netlab_topogen/test_census_geography.py) |
| CENSUS-JOIN | On an explicit length limit, join road segments that meet at a junction without coordinates and lie in the same metros. Keep corridor lengths, metro lengths and located places, and document which failure laws change. | CENSUS-METRO-MARKS | not needed | implemented | [Joining](geography.md#join-road-segments), [Census tests](../tests/netlab_topogen/test_census_geography.py) |
| RECIPE-SITES | Generate PoPs and data centres with same-named physical site places inside their tagged metros. | RECIPE-GEOGRAPHY | not needed | implemented | [Sites recipe](recipes.md#generate-sites), [sites tests](../tests/netlab_topogen/test_sites.py) |
| RECIPE-SITE-LINKS | Connect sites with stable names and positive recipe capacities. Derive integer metrics from metro cable arcs and corridor lengths. | RECIPE-SITES | not needed | implemented | [Site links recipe](recipes.md#connect-sites), [site links tests](../tests/netlab_topogen/test_site_links.py) |
| RECIPE-TRAFFIC | Generate `uniform`, `gravity` or `random_hose` demand matrices in model units, or reuse a frozen matrix. `gravity` and `random_hose` support hard same-metro exclusion. | RECIPE-SITES | not needed | implemented | [Traffic recipe](recipes.md#generate-or-replay-traffic), [traffic tests](../tests/netlab_topogen/test_traffic.py) |
| RECIPE-SIZING | Provision plain site links from the selected traffic matrix before wiring. Without an explicit quantum, round fractional requirements up to a whole model unit. | RECIPE-SITE-LINKS, RECIPE-TRAFFIC | not needed | implemented | [Sizing recipe](recipes.md#size-site-links-from-traffic), [sizing tests](../tests/netlab_topogen/test_sizing.py) |
| RECIPE-AUGMENT | Multiply the capacity of chosen links after sizing and before wiring, keeping their route and metric. Record each raised link with its capacity before and after. | RECIPE-SIZING | not needed | implemented | [Augment recipe](recipes.md#raise-the-capacity-of-chosen-links), [augment tests](../tests/netlab_topogen/test_augment.py) |
| SITE-BLUEPRINTS | Package the `single_router`, `clos_l16_s4`, `dragonfly_a3_h2_g7`, `dragonfly_custom_g4` and `dc_region` blueprints as a NetLab-Model library. | – | not needed | implemented | [Site blueprints](recipes.md#site-blueprints), [tests](../tests/netlab_topogen/test_site_blueprints.py) |
| RECIPE-WIRING | Apply PoP and data-centre designs, pair edge devices and preserve each site link's budget exactly in both directions. A positive wire or surviving circuit capacity below the fixed quantum is refused by the solver. Set a finer resolution. | RECIPE-SIZING, WIRE-SPLIT, SITE-BLUEPRINTS | not needed | implemented | [Wiring recipe](recipes.md#wire-a-sized-site-network), [wiring tests](../tests/netlab_topogen/test_wiring.py) |
| RECIPE-EQUIPMENT | Assign platforms by role and fit both ends of each site wire from the component library. Replace the optics of a site design by role pair and count them again. Accept one table for several designs. | RECIPE-WIRING | not needed | implemented | [Equipment recipe](recipes.md#equip-a-wired-network), [equipment tests](../tests/netlab_topogen/test_equipment.py) |
| RECIPE-PORTS | Add physical port circuits under metro cables and corridors. Assign ports to declared line-card layouts in wire-name order and check each platform's socket and slot limits. | RECIPE-EQUIPMENT | not needed | implemented | [Ports recipe](recipes.md#place-ports-and-line-cards), [port tests](../tests/netlab_topogen/test_ports.py) |
| RECIPE-FAILURE-POOLS | Record the resolved failure pools and total highway segment length on the final build-record entry. Report a missing segment length at that entry. | RECIPE-PORTS | not needed | implemented | [Build records](recipes.md#the-record-of-a-run), [pool tests](../tests/netlab_topogen/test_failure_pools.py) |
| RECIPE-PARITY | Check four packaged designs against fixed device counts, wire pairs, metrics and capacities. | RECIPE-WIRING | not needed | implemented | [Design wiring tests](../tests/netlab_topogen/test_wiring.py), [site blueprint tests](../tests/netlab_topogen/test_site_blueprints.py) |

## Deferred

Not scheduled. One entry per item: what it is, and why it is not scheduled or what would make it worth doing.

- **Single-route TE sizing**: offer a separate link-sizing setting that sends each demand over one deterministically
  selected cheapest route, with a clear distinction from the current equal split across cheapest next hops; no current
  consumer needs that sizing model.
- **Cross-Python traffic-volume rounding**: make `gravity` and `random_hose` volume generation identical across supported Python
  versions only if last-bit differences begin to affect a consumer or reproducible artifacts; some builtin sums still
  vary by interpreter, but replacing them solely for byte identity would change existing volumes without a demonstrated
  downstream benefit.
- **Tier of each generated device**: write `attrs.tier` beside the `attrs.role` that the site blueprints already set
  (`netlab_topogen/site_blueprints.yml`: `core`, `spine`, `leaf`, `dc`; metro sites set `pop` and `dc` in
  `netlab_topogen/_sites.py`). The tier is an integer, 1 for the topmost tier and growing downward, as in the tier
  numbering of RFC 7938 §3.2. Readers that order a fabric by tier, such as NetLab's plan views, read `attrs.tier` when
  it is declared and otherwise infer tiers from the Clos structure, which covers only Clos shapes; no generated model
  declares a tier today. Worth doing once NetLab publishes its attribute convention, so the numbering matches it.
- **Device groups of unequal size**: a user wants every site link to survive the loss of one device group. Wiring
  promises to visit every group before repeating one only for equal groups
  ([wiring](recipes.md#wire-a-sized-site-network)). With groups of one and three devices the cycle is `a[1], b[1],
  b[2], b[3]` (`_device_cycle` in `netlab_topogen/_wiring.py`), so a link of two lines can end on `b[2]` and `b[3]`
  alone. Taking a device of the smaller group more often would break the even line count per device, so first decide
  which of the two matters more.
- **Augmentation that keeps earlier wiring**: add the wires of an augmented link after `wiring`, so that every earlier wire
  keeps its devices. Today `wiring` runs on the raised budgets, and with `wire_capacity` a larger budget can move wires of
  other links to other devices of the same site. Worth doing once users plan work on a network in service instead of
  comparing two designs.
- **Augmentation by an amount or to a minimum**: let an `augment` entry add a capacity or raise a link to a stated
  minimum. An amount for a whole corridor first needs a rule that divides it among the corridor's links.
- **Publishing trigger instructions**: document package publication from a published GitHub release and the manual Test
  PyPI path, matching `.github/workflows/publish.yml`; defer to the next release-instruction update.

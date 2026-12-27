"""Generate network models with a recipe of steps."""

from ._add import Origins as Origins
from ._augment import augment as augment
from ._census import geography_from_census as geography_from_census
from ._equipment import equipment as equipment
from ._geography import geography as geography
from ._link_places import PlaceGroup as PlaceGroup
from ._ports import ports as ports
from ._read_links import LinkImportError as LinkImportError
from ._read_links import LinkList as LinkList
from ._read_links import MissingMeasurement as MissingMeasurement
from ._read_links import read_links as read_links
from ._recipe import RecipePosition as RecipePosition
from ._recipe import Step as Step
from ._recipe import StepRecord as StepRecord
from ._recipe import add as add
from ._recipe import check_recipe as check_recipe
from ._recipe import check_records as check_records
from ._recipe import run as run
from ._site_links import site_links as site_links
from ._sites import sites as sites
from ._sizing import sizing as sizing
from ._split import split_capacity as split_capacity
from ._traffic import traffic as traffic
from ._wiring import wiring as wiring


def builtin_steps() -> dict[str, Step]:
    """Return a new dictionary of the built-in recipe steps by name."""
    return {
        "add": add,
        "geography": geography,
        "geography_from_census": geography_from_census,
        "sites": sites,
        "site_links": site_links,
        "traffic": traffic,
        "sizing": sizing,
        "augment": augment,
        "ports": ports,
        "wiring": wiring,
        "equipment": equipment,
    }


__all__ = [
    "LinkImportError",
    "LinkList",
    "MissingMeasurement",
    "Origins",
    "PlaceGroup",
    "RecipePosition",
    "Step",
    "StepRecord",
    "add",
    "augment",
    "builtin_steps",
    "check_recipe",
    "check_records",
    "equipment",
    "geography",
    "geography_from_census",
    "ports",
    "read_links",
    "run",
    "site_links",
    "sites",
    "sizing",
    "split_capacity",
    "traffic",
    "wiring",
]

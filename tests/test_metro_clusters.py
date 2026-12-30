"""Tests for metro clusters module."""

import math
import tempfile
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

import geopandas as gpd
import pandas as pd
import pytest
import yaml
from shapely.geometry import Polygon, box

from netlab_topogen._config import ClusteringConfig
from netlab_topogen._metro_clusters import MetroCluster, load_metro_clusters
from netlab_topogen._naming import metro_slug

BOUNDARY = Path("boundary.zip")


@pytest.mark.parametrize("value", [None, 123])
def test_metro_slug_refuses_non_text_names(value):
    with pytest.raises(ValueError, match=f"metro name must be text, got {value!r}"):
        metro_slug(value)
    assert metro_slug("None") == "none"


@pytest.fixture(autouse=True)
def conus_boundary(monkeypatch):
    def create_mask(path, crs):
        assert path == BOUNDARY
        mask = gpd.GeoDataFrame(geometry=[box(-125, 20, -60, 55)], crs="EPSG:4326")
        return mask.to_crs(crs)

    monkeypatch.setattr("netlab_topogen._geo_utils.create_conus_mask", create_mask)


class TestMetroCluster:
    @pytest.fixture
    def sample_cluster(self):
        return MetroCluster(
            metro_id="63217",
            name="new-york--newark",
            name_orig="New York--Newark, NY--NJ--CT",
            coordinates=(586515.2, 4506242.8),
            radius=53.4,
        )

    def test_cluster_creation(self, sample_cluster):
        assert sample_cluster.metro_id == "63217"
        assert sample_cluster.name == "new-york--newark"
        assert sample_cluster.name_orig == "New York--Newark, NY--NJ--CT"

        assert sample_cluster.coordinates[0] == 586515.2
        assert sample_cluster.coordinates[1] == 4506242.8
        assert sample_cluster.radius == 53.4

    def test_cluster_immutable(self, sample_cluster):
        with pytest.raises(AttributeError):
            sample_cluster.metro_id = 999

    def test_stores_one_identifier_and_representative_point(self, sample_cluster):
        assert sample_cluster.coordinates == (586515.2, 4506242.8)
        assert not hasattr(sample_cluster, "uac_code")
        assert not hasattr(sample_cluster, "node_key")


class TestLoadMetroClusters:
    @pytest.fixture
    def mock_uac_data(self):
        """Create mock UAC GeoDataFrame for testing."""
        polygons = []
        names = []
        uac_codes = []
        land_areas = []

        for i in range(5):
            size = 0.1 + i * 0.05  # Varying sizes
            x_center = -100 + i * 2
            y_center = 40 + i

            polygon = Polygon(
                [
                    (x_center - size, y_center - size),
                    (x_center + size, y_center - size),
                    (x_center + size, y_center + size),
                    (x_center - size, y_center + size),
                ]
            )
            polygons.append(polygon)
            names.append(f"Urban Area {i + 1}")
            uac_codes.append(f"UAC{i + 1:02d}")
            # Land areas in m² (decreasing order so we can test top-k selection)
            land_areas.append((5 - i) * 10_000_000)  # 50M, 40M, 30M, 20M, 10M m²

        gdf = gpd.GeoDataFrame(
            {
                "NAME20": names,
                "UACE20": uac_codes,
                "ALAND20": land_areas,
            },
            geometry=polygons,
            crs="EPSG:4326",
        )

        return gdf

    @pytest.fixture
    def temp_uac_file(self, mock_uac_data):
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            temp_path = Path(tmp.name)

        # Save mock data to temporary shapefile then zip
        with tempfile.TemporaryDirectory() as temp_dir:
            shp_path = Path(temp_dir) / "test_uac.shp"
            mock_uac_data.to_file(shp_path)

            import zipfile

            with zipfile.ZipFile(temp_path, "w") as zf:
                for file_path in Path(temp_dir).glob("test_uac.*"):
                    zf.write(file_path, file_path.name)

        yield temp_path

        temp_path.unlink()

    def test_load_basic_functionality(self, temp_uac_file, mock_uac_data):
        clustering_config = ClusteringConfig(max_uac_radius=100.0)

        clusters = load_metro_clusters(
            uac_path=temp_uac_file,
            conus_boundary_path=BOUNDARY,
            target_crs="EPSG:3857",
            clustering_config=replace(clustering_config, metro_clusters=3),
        )

        assert len(clusters) == 3
        assert all(isinstance(c, MetroCluster) for c in clusters)
        # The direct generate -> build API must emit ordinary YAML scalars.
        yaml.safe_dump([asdict(cluster) for cluster in clusters])

        for i in range(len(clusters)):
            expected_uace = f"UAC{i + 1:02d}"

            assert clusters[i].metro_id == expected_uace
            assert clusters[i].name == f"urban-area-{i + 1}"
            assert clusters[i].name_orig == f"Urban Area {i + 1}"

    def test_load_insufficient_areas(self, temp_uac_file):
        clustering_config = ClusteringConfig()

        with pytest.raises(ValueError, match="Only 5 urban areas available"):
            load_metro_clusters(
                uac_path=temp_uac_file,
                conus_boundary_path=BOUNDARY,
                target_crs="EPSG:3857",
                clustering_config=replace(clustering_config, metro_clusters=10),
            )

    def test_override_selects_largest_match_with_non_numeric_index(
        self, temp_uac_file, mock_uac_data, monkeypatch
    ):
        areas = mock_uac_data.iloc[[4, 2, 0, 3, 1]].copy()
        areas.index = ["last", "middle", "largest", "fourth", "second"]
        monkeypatch.setattr(gpd, "read_file", lambda *args, **kwargs: areas)
        clusters = load_metro_clusters(
            uac_path=temp_uac_file,
            conus_boundary_path=BOUNDARY,
            target_crs="EPSG:3857",
            clustering_config=ClusteringConfig(
                metro_clusters=1,
                max_uac_radius=100.0,
                override_metro_clusters=["Urban Area"],
            ),
        )
        assert [cluster.metro_id for cluster in clusters] == ["UAC01"]

    def test_load_file_not_found(self):
        nonexistent_path = Path("nonexistent_file.zip")

        clustering_config = ClusteringConfig()

        with pytest.raises(OSError, match="Cannot read urban-area ZIP file"):
            load_metro_clusters(
                uac_path=nonexistent_path,
                conus_boundary_path=BOUNDARY,
                target_crs="EPSG:3857",
                clustering_config=replace(clustering_config, metro_clusters=3),
            )

    def test_radius_calculation(self, temp_uac_file):
        clustering_config = ClusteringConfig(max_uac_radius=100.0)

        clusters = load_metro_clusters(
            uac_path=temp_uac_file,
            conus_boundary_path=BOUNDARY,
            target_crs="EPSG:3857",
            clustering_config=replace(clustering_config, metro_clusters=2),
        )

        expected_radius_1 = math.sqrt(50 / math.pi)  # r = sqrt(area/π)
        assert abs(clusters[0].radius - expected_radius_1) < 0.1

        expected_radius_2 = math.sqrt(40 / math.pi)
        assert abs(clusters[1].radius - expected_radius_2) < 0.1

    def test_numpy_array_indexing(self, temp_uac_file):
        clustering_config = ClusteringConfig(max_uac_radius=100.0)

        clusters = load_metro_clusters(
            uac_path=temp_uac_file,
            conus_boundary_path=BOUNDARY,
            target_crs="EPSG:3857",
            clustering_config=replace(clustering_config, metro_clusters=1),
        )

        assert isinstance(clusters[0].radius, float)
        assert clusters[0].radius > 0

    def test_radius_capping(self, temp_uac_file):
        clustering_config = ClusteringConfig(max_uac_radius=2.0)  # Very small cap

        clusters = load_metro_clusters(
            uac_path=temp_uac_file,
            conus_boundary_path=BOUNDARY,
            target_crs="EPSG:3857",
            clustering_config=replace(clustering_config, metro_clusters=1),
        )

        assert clusters[0].radius == 2.0

    def test_coordinate_precision(self, temp_uac_file):
        clustering_config = ClusteringConfig()

        clusters = load_metro_clusters(
            uac_path=temp_uac_file,
            conus_boundary_path=BOUNDARY,
            target_crs="EPSG:3857",
            clustering_config=replace(clustering_config, metro_clusters=1),
        )

        cluster = clusters[0]

        assert cluster.coordinates[0] == round(cluster.coordinates[0], 1)
        assert cluster.coordinates[1] == round(cluster.coordinates[1], 1)

        assert cluster.radius == round(cluster.radius, 2)

    @patch("netlab_topogen._geo_utils.create_conus_mask")
    def test_conus_filtering(self, mock_conus_mask, temp_uac_file, mock_uac_data):
        # Create mock CONUS mask that excludes the last 2 areas
        mock_mask_geom = Polygon([(-102, 38), (-98, 38), (-98, 42), (-102, 42)])
        mock_conus_gdf = gpd.GeoDataFrame(
            {}, geometry=[mock_mask_geom], crs="EPSG:3857"
        )
        mock_conus_mask.return_value = mock_conus_gdf

        boundary_path = Path("mock_boundary.zip")

        # Mock the GeoSeries intersection to return only first 3 areas
        with patch("geopandas.GeoSeries.intersects") as mock_intersects:
            mock_intersects.return_value = pd.Series([True, True, True, False, False])

            clustering_config = ClusteringConfig()

            clusters = load_metro_clusters(
                uac_path=temp_uac_file,
                target_crs="EPSG:3857",
                clustering_config=replace(clustering_config, metro_clusters=2),
                conus_boundary_path=boundary_path,
            )

        assert len(clusters) == 2
        mock_conus_mask.assert_called_once_with(boundary_path, "EPSG:4326")

    @patch("netlab_topogen._geo_utils.create_conus_mask")
    def test_conus_filtering_multiple_geometries(self, mock_conus_mask, temp_uac_file):
        # Create mock CONUS mask with multiple geometries (e.g. Alaska + CONUS)
        main_conus = Polygon([(-102, 38), (-98, 38), (-98, 42), (-102, 42)])
        alaska_strip = Polygon([(-150, 60), (-140, 60), (-140, 65), (-150, 65)])

        mock_conus_gdf = gpd.GeoDataFrame(
            {}, geometry=[main_conus, alaska_strip], crs="EPSG:3857"
        )
        mock_conus_mask.return_value = mock_conus_gdf

        boundary_path = Path("mock_boundary.zip")

        with patch("geopandas.GeoSeries.intersects") as mock_intersects:
            mock_intersects.return_value = pd.Series([True, True, False, False, False])

            clustering_config = ClusteringConfig()

            clusters = load_metro_clusters(
                uac_path=temp_uac_file,
                target_crs="EPSG:3857",
                clustering_config=replace(clustering_config, metro_clusters=2),
                conus_boundary_path=boundary_path,
            )

        assert len(clusters) == 2
        assert mock_intersects.called

    def test_representative_point_vs_centroid(self):
        # Create a concave polygon where centroid falls outside
        concave_coords = [
            (0, 0),
            (10, 0),
            (10, 5),
            (2, 5),
            (2, 3),
            (8, 3),
            (8, 2),
            (2, 2),
            (2, 10),
            (0, 10),
        ]
        concave_polygon = Polygon(concave_coords)

        # Centroid falls outside this concave polygon
        centroid = concave_polygon.centroid
        representative = concave_polygon.representative_point()

        # Representative point should be inside, centroid might not be
        assert concave_polygon.contains(representative)

        from shapely.geometry import Point

        assert isinstance(centroid, Point)
        assert isinstance(representative, Point)


def test_unmatched_override_does_not_fall_back_to_largest(tmp_path, monkeypatch):
    path = tmp_path / "metros.zip"
    path.touch()
    frame = gpd.GeoDataFrame(
        {"NAME20": ["Actual Metro"], "UACE20": ["1"], "ALAND20": [1000]},
        geometry=[box(-100, 40, -99, 41)],
        crs="EPSG:4326",
    )
    monkeypatch.setattr(gpd, "read_file", lambda *a, **kw: frame)
    with pytest.raises(ValueError, match="matched no metros"):
        load_metro_clusters(
            path,
            "EPSG:5070",
            ClusteringConfig(metro_clusters=1, override_metro_clusters=["Typo"]),
            BOUNDARY,
        )


@pytest.fixture
def read_areas(tmp_path, monkeypatch):
    """Load the named areas, the first with the most land."""
    path = tmp_path / "metros.zip"
    path.touch()

    def load(names, **clustering):
        count = len(names)
        frame = gpd.GeoDataFrame(
            {
                "NAME20": names,
                "UACE20": [str(i) for i in range(count)],
                "ALAND20": [1000 * (count - i) for i in range(count)],
            },
            geometry=[box(-100 + i, 40, -99.5 + i, 41) for i in range(count)],
            crs="EPSG:4326",
        )
        monkeypatch.setattr(gpd, "read_file", lambda *a, **kw: frame)
        clusters = load_metro_clusters(
            path, "EPSG:5070", ClusteringConfig(**clustering), BOUNDARY
        )
        return [cluster.name_orig for cluster in clusters]

    return load


AREAS = ["Columbus, OH", "McAllen, TX", "Columbus, GA--AL", "Akron, OH"]


@pytest.mark.parametrize(
    ("exclude", "override", "chosen"),
    [
        ([], [], ["Columbus, OH", "McAllen, TX"]),
        (["mcallen"], [], ["Columbus, OH", "Columbus, GA--AL"]),
        (["Columbus"], [], ["McAllen, TX", "Akron, OH"]),
        (["Columbus", "OH$"], [], ["McAllen, TX"]),
        (["OH$"], ["Columbus"], ["Columbus, GA--AL", "McAllen, TX"]),
    ],
)
def test_an_excluded_area_leaves_its_place_to_the_next(
    read_areas, exclude, override, chosen
):
    for patterns in (exclude, exclude[::-1]):
        assert chosen == read_areas(
            AREAS,
            metro_clusters=len(chosen),
            exclude_metro_clusters=patterns,
            override_metro_clusters=override,
        )


def test_exclusions_that_cannot_hold_are_refused(read_areas):
    def refusal(**clustering):
        with pytest.raises(ValueError) as error:
            read_areas(AREAS, **clustering)
        return str(error.value)

    assert refusal(metro_clusters=2, exclude_metro_clusters=["Mcalen"]) == (
        "exclude_metro_clusters: 'Mcalen' matches no urban area"
    )
    assert refusal(
        metro_clusters=2,
        exclude_metro_clusters=["McAllen"],
        override_metro_clusters=["TX$"],
    ) == (
        "override_metro_clusters: 'TX$' matches only areas that "
        "exclude_metro_clusters leaves out"
    )
    assert refusal(metro_clusters=3, exclude_metro_clusters=["OH$"]) == (
        "Only 2 urban areas available in the contiguous states without the excluded "
        "ones, but 3 requested"
    )

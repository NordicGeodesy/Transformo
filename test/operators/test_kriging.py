"""
Tests for transformo.operators.kriging.
"""

from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from transformo.operators.kriging import GeoidfitOperator, KrigingOperator


def test_kriging_operator_instantiation():
    """Check that the input grid and tuning parameters are accepted."""
    op = KrigingOperator(
        geotiff=Path("input.tif"),
        residual_surface=Path("residual.tif"),
        s_half=20.0,
        stddev_minimum=0.01,
    )

    assert isinstance(op, KrigingOperator)
    assert op.geotiff == Path("input.tif")
    assert op.residual_surface == Path("residual.tif")
    assert op.s_half == 20.0
    assert op.stddev_minimum == 0.01


def test_geoidfit_operator_instantiation():
    """Check that the gravimetric geoid alias is accepted."""
    op = GeoidfitOperator(
        gravimetric_geoid=Path("input.tif"),
        fitted_geoid=Path("fitted.tif"),
        s_half=20.0,
        stddev_minimum=0.01,
    )

    assert isinstance(op, GeoidfitOperator)
    assert op.gravimetric_geoid == Path("input.tif")
    assert op.fitted_geoid == Path("fitted.tif")


@pytest.fixture(params=[KrigingOperator, GeoidfitOperator])
def operator(request, tmp_path, monkeypatch):
    """Create an operator with a small geographic grid in an isolated directory."""
    monkeypatch.chdir(tmp_path)
    grid = Path("input.tif")

    with rasterio.open(
        grid,
        mode="w",
        driver="GTiff",
        width=5,
        height=5,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(11.75, 55.25, 0.1, 0.1),
    ) as dataset:
        dataset.write(np.full((5, 5), 10.0, dtype=np.float32), 1)

    settings = {
        "residual_surface": Path("residual.tif"),
        "s_half": 20.0,
        "stddev_minimum": 0.01,
    }

    if request.param is GeoidfitOperator:
        return GeoidfitOperator(
            gravimetric_geoid=grid,
            corrector_surface=Path("corrector.tif"),
            fitted_geoid=Path("fitted.tif"),
            **settings,
        )

    return KrigingOperator(geotiff=grid, **settings)


@pytest.fixture
def estimated_operator(operator: KrigingOperator):
    """Estimate a surface from points inside the grid."""
    source_coordinates = np.array(
        [
            [11.9, 54.9, 40.0, 2020.0],
            [12.0, 55.0, 41.0, 2020.0],
            [12.1, 55.1, 42.0, 2020.0],
        ]
    )
    target_coordinates = source_coordinates.copy()
    target_coordinates[:, 2] -= [9.9, 10.1, 10.2]
    weights = np.ones((3,3))

    operator.estimate(source_coordinates, target_coordinates, weights, weights)

    return operator, source_coordinates


def test_kriging_and_geoidfit_as_estimators(estimated_operator):
    """Check that estimation writes readable grids with finite values."""
    op, _ = estimated_operator
    error_grid = op.residual_surface.with_stem(f"{op.residual_surface.stem}_errors")
    output_grids = [op.residual_surface, error_grid]

    if isinstance(op, GeoidfitOperator):
        output_grids.extend([op.corrector_surface, op.fitted_geoid])

    for path in output_grids:
        with rasterio.open(path) as dataset:
            values = dataset.read(1)

        assert values.shape == (5, 5)
        assert np.isfinite(values).all()

        if path == error_grid:
            assert np.all(values >= 0.0)


def test_kriging_and_geoidfit_as_operators(estimated_operator):
    """Check that the estimated grid can be used for a round trip."""
    op, source_coordinates = estimated_operator

    transformed = op.forward(source_coordinates)
    assert transformed.shape == source_coordinates.shape
    assert np.isfinite(transformed).all()

    # Test that x and y coordinate components remain untouched.
    # We dont test the transformed z-values, since the algorithm can be tuned, and
    # might even be changed in the future (e.g. another covariance function)
    np.testing.assert_allclose(
        transformed[:, :2], source_coordinates[:, :2], rtol=0.0, atol=1e-9
    )

    roundtripped = op.inverse(transformed)
    np.testing.assert_allclose(roundtripped, source_coordinates, rtol=0.0, atol=1e-8)

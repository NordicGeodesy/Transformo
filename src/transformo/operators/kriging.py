from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

import numpy as np
from pydantic import Field
from pyproj import Transformer
from pyproj.enums import TransformDirection

from transformo._typing import CoordinateMatrix
from transformo.core import Operator
from transformo.datatypes import Parameter
from transformo.datasources.geotiff import (
    get_geotiff_points,
    read_geotiff_metadata,
    write_geotiff,
)
from transformo.operators import Helmert3Param
from transformo.operators import ProjOperator


def _pairwise_euclidean_distances(
    x_geogr: tuple[np.ndarray],
    y_geogr: tuple[np.ndarray] = None,
) -> np.ndarray:
    """
    Compute euclidean distances between points given in geographic coordinates

    `X` and `Y` are assumed to be tuples containing two or three equal length 1D-arrays,
    each representing longitude, latitude and possibly ellipsoidal height coordinate
    components. If height is not given, 0 is assumed.

    `X` and `Y` can have different number of points and if `Y` is not given, the distances
    between all points in `X` are then computed.
    """
    if y_geogr is None:
        y_geogr = x_geogr

    x_geocentr = _transform_geogr_2_geocentr(*x_geogr)
    y_geocentr = _transform_geogr_2_geocentr(*y_geogr)

    x_geocentr = np.vstack([*x_geocentr]).T
    y_geocentr = np.vstack([*y_geocentr]).T

    coordinate_diffs = x_geocentr[:, None, :] - y_geocentr[None, :, :]
    distances = np.sqrt((coordinate_diffs**2).sum(-1))
    return distances


def _transform_geogr_2_geocentr(
    lon: np.ndarray, lat: np.ndarray, ellpsh: np.ndarray = None
):
    """
    Transform lists of coordinates from geographic to geocentric

    Ellipsoidal height of 0 is assumed if not given.
    """
    if ellpsh is None:
        ellpsh = np.zeros(lon.shape)

    transformer = Transformer.from_crs("EPSG:4326", "EPSG:4936", always_xy=True)
    x, y, z = transformer.transform(lon, lat, ellpsh)

    return (
        np.asarray(x, dtype=float),
        np.asarray(y, dtype=float),
        np.asarray(z, dtype=float),
    )


class KrigingOperator(Operator):
    """
    A kriging operator with prior covariance function

    Determines kriging weights based on the difference in Z-components between target and
    source coordinates. It is assumed that any systematic trends between source and target
    have been removed before invoking the KrigingOperator.

    The operator is implemented so as to mimic the Gravsoft "fitgeoid" program as
    closely as possible.

    The prediction points are taken as the grid cell centers of a geotiff-image provided
    to the operator. The predictions are then saved in the same format.

    The resulting geotiff grid can then be used as a transformation surface between
    source- and target coordinates, e.g. by employing PROJ's vgridshift operator, which
    performs bilinear interpolation.

    """
    type: Literal["kriging_operator"] = "kriging_operator"

    # Tuning parameters
    s_half: float = None
    stddev_minimum: float = None

    geotiff: Path = None

    # Names of output residual surface
    residual_surface: Path = None

    # These params are only declared so we can use them internally. They are not meant to
    # be set by the user
    c0: Optional[float] = None
    _params: Optional[list] = []

    def _parameter_list(self) -> list[Parameter]:
        params: list[Parameter] = []
        params.append(Parameter("C0", self.c0))
        return self._params + params

    def _proj_name(self) -> str:
        return "vgridshift"

    @property
    def proj_string(self):
        return f"+proj=vgridshift +grids=./{self.residual_surface} +multiplier=1"

    def forward(self, coordinates: CoordinateMatrix) -> CoordinateMatrix:
        """
        Forward method of the kriging operator.
        """
        transformer = Transformer.from_pipeline(self.proj_string)
        transformed = np.asarray(
            transformer.transform(*coordinates.T, direction=TransformDirection.FORWARD)
        ).T

        return transformed

    def inverse(self, coordinates: CoordinateMatrix) -> CoordinateMatrix:
        """
        Inverse method of the kriging operator.
        """
        transformer = Transformer.from_pipeline(self.proj_string)
        transformed = np.asarray(
            transformer.transform(*coordinates.T, direction=TransformDirection.INVERSE)
        ).T

        return transformed

    def covariance_function(
        self, distances: np.ndarray, c0: float, s_half: float
    ) -> np.ndarray:
        """
        Compute covariance between points, given their pairwise-distances

        A "2nd order Markov" function of the form:

            c(s) = c0 * (1 + s/alpha) * exp(-s/alpha)

        is used, where `c0` is the assumed prior variance (i.e. the sill estimated from
        variogram analysis), and alpha is the range-parameter, i.e. the characteristic
        spatial scale of features.

        We have approximately that alpha = 0.595*s_half, where s_half is the "halving
        distance" of the covariance function. This can be seen by solving
        1/2 c(0) = 1/2 c0 = c(s_half).
        """
        # Distances are assumed to be in meters, so we multiply by 1000 to let users give
        # s_half in kilometers
        alpha = 0.595 * s_half * 1000

        # For numeric stability we ensure alpha > 0
        alpha = float(max(alpha, 1e-12))

        return c0 * (1.0 + distances / alpha) * np.exp(-distances / alpha)

    def estimate_sill(self, data: np.ndarray):
        """
        Estimate sill (variance) of the data

        If sill is lower than some prior known variance (possibly due to low number of
        data points), then sill is set to the minimum variance.
        """
        c0_min = self.stddev_minimum**2

        c0 = float(np.var(data, ddof=1))
        return max(c0, c0_min)

    def invert_kriging_matrix(
        self,
        distances: np.ndarray,
        obs_var: np.ndarray,
    ):
        """
        Construct and invert the ordinary kriging matrix

        `distances` is assumed to be the square matrix holding all the distances between
        kriging points. Thus the diagonal is all 0's.
        """
        n = len(distances)
        c0_min = self.stddev_minimum**2

        # Set observation variances to the minimum value, if they are too small
        obs_var = np.maximum(obs_var, c0_min)

        cov_xx = self.covariance_function(distances, self.c0, self.s_half)

        # Add observation variances which act as a nugget-effect
        cov_xx += np.eye(n) * obs_var

        # Add the ordinary-kriging constraint.
        K = np.zeros((n + 1, n + 1))
        K[:n, :n] = cov_xx
        K[:n, n] = 1.0
        K[n, :n] = 1.0
        K[n, n] = 0.0

        inv_cov_xx = np.linalg.inv(K)

        return inv_cov_xx

    def compute_predictions(
        self,
        residuals: np.ndarray,
        inv_cov_xx: np.ndarray,
        cov_xy: np.ndarray,
    ):
        """
        Compute the predicted residual surface
        """
        n, m = cov_xy.shape

        RHS = np.vstack([cov_xy, np.ones((1, m))])

        sol = inv_cov_xx @ RHS

        weights = sol[:n, :]
        mu = sol[-1, :]

        predictions_flat = residuals @ weights

        # Compute kriging variance as c0 - c^T w + mu.
        # einsum is equivalent to this: (cov_xy * weights).sum(axis=0)
        # or this: np.diag(cov_xy.T @ weights) (this one runs of out memory)
        # but einsum is way faster
        cTw = np.einsum("im,im->m", cov_xy, weights)

        sigma2 = self.c0 - cTw + mu
        sigma2 = np.maximum(sigma2, 0.0)

        return predictions_flat, sigma2

    def estimate(
        self,
        source_coordinates: CoordinateMatrix,
        target_coordinates: CoordinateMatrix,
        source_weights: CoordinateMatrix,
        target_weights: CoordinateMatrix,
    ) -> None:
        """
        Estimate the residual surface using ordinary kriging

        We use kriging to estimate all the grid points in an interpolation grid,
        representing the residual surface. The interpolation grid can then be used by PROJ
        as the transformation between source and target.
        """
        lon, lat = target_coordinates[:, 0], target_coordinates[:, 1]

        # Use the GeoTIFF grid points as kriging prediction points
        p_lon, p_lat, _ = get_geotiff_points(self.geotiff)

        residuals = target_coordinates[:, 2] - source_coordinates[:, 2]

        # Estimate the sill from residual variance, subject to the minimum variance.
        self.c0 = self.estimate_sill(residuals)

        # Treat inverse target weights as observation variances.
        obs_var = 1 / target_weights[:, 2]

        xx_distances = _pairwise_euclidean_distances(x_geogr=(lon, lat))
        inv_cov_xx = self.invert_kriging_matrix(
            xx_distances,
            obs_var=obs_var,
        )

        # Compute covariance between observation and prediction points.
        xy_distances = _pairwise_euclidean_distances(
            x_geogr=(lon, lat), y_geogr=(p_lon, p_lat)
        )
        cov_xy = self.covariance_function(xy_distances, self.c0, self.s_half)

        residuals_predictions, sigma2 = self.compute_predictions(
            residuals, inv_cov_xx, cov_xy
        )

        # Reuse the input grid metadata for both output rasters
        metadata = read_geotiff_metadata(self.geotiff)

        error_grid_filename = self.residual_surface.with_stem(
            self.residual_surface.stem + "_errors"
        )

        write_geotiff(self.residual_surface, data_flat=residuals_predictions, metadata=metadata)

        # Output standard deviations in mm
        write_geotiff(error_grid_filename, data_flat=np.sqrt(sigma2) * 1000, metadata=metadata)


class GeoidfitOperator(KrigingOperator):
    """
    A geoid fitting operator that estimates a fitted geoid from
    ellipsoidal and levelled heights, and a gravimetric geoid model

    The value of the gravimetric geoid tif-file is sampled at the target points. It is
    assumed that the tif-file is well-behaved, i.e. does not contain NaN's, NODATA or
    other markers of bad data.

    The operator's "estimate" method produces 4 tif-files:

        fitted_geoid: The main transformation, that transforms the ellipsoidal height
            into physical heights
        corrector_surface: The difference between the fitted and gravimetric geoid models
        residual_surface: Kriged surface, i.e. corrector surface without trend
        residual_surface_errors: Estimated kriging errors

    """
    type: Literal["geoidfit"] = "geoidfit"

    # Name of input gravimetric geoid grid
    geotiff: Path = Field(alias="gravimetric_geoid")

    # Names of output grids
    residual_surface: Optional[Path] = "residual_surface.tif"
    corrector_surface: Optional[Path] = "corrector_surface.tif"
    fitted_geoid: Optional[Path] = "fitted_geoid.tif"

    # These params are only declared so we can use them internally. They are not meant to
    # be set by the user
    _params: Optional[list] = []

    @property
    def gravimetric_geoid(self) -> Path:
        return self.geotiff

    def _proj_name(self) -> str:
        return "vgridshift"

    @property
    def proj_string(self) -> str:
        return f"+proj=vgridshift +grids=./{self.fitted_geoid} +multiplier=-1"

    def estimate(
        self,
        source_coordinates: CoordinateMatrix,
        target_coordinates: CoordinateMatrix,
        source_weights: CoordinateMatrix,
        target_weights: CoordinateMatrix,
    ) -> None:
        """
        Estimate the fitted geoid using ordinary kriging

        In the general case we usually estimate a transformation like so:

            target = f(source) + ε

        where both target and source are formally vectors representing a point in 3D
        space, i.e. with an X, Y, and Z component:

            source = [lon_s, lat_s, Z_s] and target = [lon_t, lat_t, Z_t]

        In this case, we use the physical heights "H" as target, and ellipsoidal
        height "h" as source, and are not concerned with explaining differences in
        geographical position of the source- and target coordinates, i.e. we assume lon_s
        = lon_t and lat_s = lat_t.

        We seek to model the differences by fitting an interpolation grid, using the
        relation h - H = N:

            f(source) = h - N_fitted

        Initially, we can use a gridded gravimetric geoid model N_grav:

            N_fitted = N_grav

        However, this will usually produce errors ε with a significant bias, due to
        different reference levels of the gravimetric geoid and the physical height
        system. Therefore we fit a corrector surface ΔN to the gravimetric geoid:

            N_fitted = N_grav + ΔN

        where the corrector surface consists of a trend surface plus a "kriged" residual
        surface.

        The errors from the kriging process can be made arbitrarily small in the fiting
        points by choosing small enough a priori errors, thus it is necessary to perform
        external validation of the fitted geoid, possibly through "leave-X-out"
        cross-validation.
        """
        # Remove the contribution from the gravimetric geoid
        gravgeoid_remover = ProjOperator(
            proj_string=(
                f"+proj=vgridshift +grids=./{self.gravimetric_geoid} +multiplier=-1"
            )
        )

        H_approx = gravgeoid_remover.forward(source_coordinates)

        detrender = Helmert3Param()
        detrender.estimate(
            source_coordinates=H_approx,
            target_coordinates=target_coordinates,
            source_weights=source_weights,
            target_weights=target_weights,
        )

        # Apply the estimated trend before fitting the residual surface
        H_approx = detrender.forward(H_approx)

        # Estimate the kriging surface using the KrigingOperator
        super().estimate(
            source_coordinates=H_approx,
            target_coordinates=target_coordinates,
            source_weights=source_weights,
            target_weights=target_weights,
        )

        # Add the internal operators' params to the GeoidFitOperator's params list
        self._params += gravgeoid_remover._parameter_list()
        self._params += detrender._parameter_list()

        residual_surface = get_geotiff_points(self.residual_surface)

        # Combine the trend and kriged residuals into the corrector surface
        # Corrector = - (Trend + Kriged)
        corrector_surface_flat = - detrender.forward(np.column_stack(residual_surface))[:, 2]

        # Add the corrector surface to the gravimetric geoid to obtain the fitted geoid.
        grav_geoid_flat = get_geotiff_points(self.gravimetric_geoid)[2]
        fitted_geoid_flat = grav_geoid_flat + corrector_surface_flat

        metadata = read_geotiff_metadata(self.gravimetric_geoid)

        write_geotiff(
            self.corrector_surface, data_flat=corrector_surface_flat, metadata=metadata
        )
        write_geotiff(self.fitted_geoid, data_flat=fitted_geoid_flat, metadata=metadata)

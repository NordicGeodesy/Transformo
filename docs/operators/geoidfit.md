# Geoid fitting
Geoid fitting is the process of estimating a vertical grid, that best transforms ellipsoidal heights to levelled heights.
The estimated surface can therefore also be considered a realization of a physical height system, that makes the height system accesible to GNSS-users.
The geoid fit operator does not operate on the horizontal (X and Y) coordinate components. Thus, the X and Y coordinate components of source and target are assumed to be identical.

## Type

`type: geoidfit`

## Options

| Option | Type | Required | Default | Description |
|--------|------|----------|---------|-------------|
| `s_half` | `float` | Yes |  | Scale parameter for collocation (kilometers) |
| `stddev_minimum` | `float` | Yes |  | Lower bound for observation standard deviations (m) |
| `gravimetric_geoid` | `str` | Yes |  | Path to gravimetric geoid geotiff grid |
| `residual_surface` | `str` | No | `residual_surface.tif` | Path to save the residual surface geotiff grid |
| `corrector_surface` | `str` | No | `corrector_surface.tif` | Path to save the corrector surface geotiff grid |
| `fitted_geoid` | `str` | No | `fitted_geoid.tif` | Path to save the fitted geoid geotiff grid |



## Example

```yaml
operators:
- name: Fit geoid
  type: geoidfit
  s_half: 60
  stddev_minimum: 0.005
  gravimetric_geoid: ./test/data/kriging_data/gravgeoid2023.tif
  residual_surface: ./examples/output/residual_surface.tif
  corrector_surface: ./examples/output/corrector_surface.tif
  fitted_geoid: ./examples/output/fitted_geoid.tif
```

## Mathematical Background
As described [here](../index.md#problem), in the general transformation sense we seek a function, that transforms the source coordinate system into the target coordinate system, given samples at stations in both systems:

$$
y = f(\beta, x) + r
$$

In geoid fitting, however, we only transform the height-component. Since the target coordinates are physical heights (denoted $H$) and the source coordinates are ellipsoidal heights (denoted $h$) we can formulate the problem as:

$$
H = f(\beta, \phi, \lambda, h) + \varepsilon = f(\beta, h) + \varepsilon
$$

where we in the following omit the transformation function's and all other quantities' dependency on geodetic latitude $\phi$ and longitude $\lambda$.

From the theory of physical geodesy, we have the basic relation, relating the ellipsoidal and physical heights:

$$
  H = h - N
$$
where $N$ is the geoid. With an appropriate model $N$, it is possible to transform ellipsoidal heights into physical heights. In principle, this model can be estimated purely from observations of the Earth's gravity field, such that:

$$
H = h - N_{grav} + \varepsilon
$$

In practice, howhever, this will yield a significant systematic bias in the residuals, due to the gravimetric geoid models often being based on *global* mean sea level, while physical height systems are based on *local* mean sea levels.

Therefore, we seek to fit a *correction* to the gravimetric geoid model, such that:

$$
H = h - N_{fitted} + \varepsilon = h - (N_{grav}+\Delta N) + \varepsilon
$$

where $\Delta N$ is known as the *corrector surface*. The details of estimating $\Delta N$ is described in [Parameter Estimation](./geoidfit.md#parameter-estimation).


### Forward and Inverse Transformations
As described above, the transformation from ellipsoidal to physical heights is just a subtraction of the value of the fitted geoid $N_{fitted}$ at the given location. The inverse transformation is the addition of the same value.

In practice, the fitted geoid model is evaluated in a gridded set of points and saved as a Geodetic TIFF Grid. This allows simple bilinear interpolation in the grid, to get the value of $N_{fitted}$ anywhere within the grid extent.

```yaml
  proj_string: +proj=vgridshift +grids=fitted_geoid.tif +multiplier=-1
```

### Parameter Estimation

The corrector surface $\Delta N$ is estimated in several steps, computing and removing succesively smaller contributions to the model. The first step removes the contribution from the gravimetric geoid $N_{grav}$:

#### Step 1
$$
H = h - N_{grav} + \varepsilon_1
$$


#### Step 2
The second step fits *some*, trend function $T$ to the residuals from step 1.
$$
\varepsilon_1 = T + \varepsilon_2
$$
The current implementation fits a simple constant bias, by employing [Transformo's own](./helmert3param.md) `helmert_3param` operator, where $H_{approx} = h - N_{grav}$ is used as source and $H$ is used as target.

 In principle, however, the trend function $T$ could take any form. Typical alternative forms use a tilted plane or higher order polynomial surfaces. Though parametric studies often show, that high order polynomial surfaces result in fast growing errors near the boundaries of the model area. This is a highly undesirable feature, since it indicates overfitting, as well as being "unphysical".

#### Step 3
The third is the most essential step. Here, a draped surface is fitted to the residuals from step 2, by means of [Kriging](#short-notes-on-kriging).

$$
\varepsilon_2 = K + \varepsilon_3
$$

#### Step 4
Combining the previous steps into a single fitted geoid model we get:

$$
H = h - N_{fitted} + \varepsilon
$$
where
$$
N_{fitted} = N_{grav} + \Delta N
$$
and finally
$$
\Delta N = - (T + K)
$$

As described [previously](#forward-and-inverse-transformations) the surface $N_{fitted}$ is the final transformation model used to transform between $H$ and $h$.

We also evaluate and save the *kriged* surface $K$ as well as the corrector surface $\Delta N$ in gridded tif-format, which are useful for post-analysis of the estimation results.

All the grids that the operator outputs, are evaluated in the same grid points as the gravimetric geoid model, that was used as input. This means that the spatial resolution is never better than that of the gravimetric model grid.

### Short notes on kriging
The following section is based on the corresponding [Wikipedia](https://en.wikipedia.org/wiki/Kriging) page.

Given $N$ samples at locations $x_i$ of some stochastic process $Z$ over a spatial domain, we compute a weighted average of the samples to estimate (interpolate) the value of the process at a new location $x_0$:

$$
\hat{Z}(x_0) = \sum_{i=1}^N w_i Z(x_i)
$$

The error of the estimator $\hat{Z}$ at point $x_0$ is given by:

$$
\epsilon (x_0) = \epsilon_0 = \hat{Z}(x_0) - Z(x_0) = \sum_i w_i Z(x_i) - Z(x_0)
$$

which in matrix form can be written as:

$$
\epsilon_0 =
\begin{bmatrix} Z(x_1) & Z(x_2) & \ldots & Z(x_N) & Z(x_0) \end{bmatrix}  \begin{bmatrix} w_1 \\ w_2  \\ \vdots \\ w_N \\ -1 \end{bmatrix} = \mathbf{Z}^T \, \begin{bmatrix} \mathbf{W} \\ -1 \end{bmatrix}
$$

The error $\epsilon$ is itself a stochastic variable that depends on the location $x$. We wish to choose the weights $\mathbf{W}$, such that the errors are **unbiased** and their **variance is minimized**. The unbiasedness requirement means that errors should have an expectancy of 0, which implies that the weights must sum to 1:

$$
E [\epsilon_0] = 0 \Rightarrow \\
E\bigg[\sum_i w_i Z(x_i) \bigg] - E\big[Z(x_0)\big] = \sum_i w_i \, E\big[ Z(x_i) \big] - E\big[Z(x_0)\big] = 0
$$

Assuming that the process is stationary means that the expectancy is constant $E\big[Z(x)\big] = \mu$. Inserting this in the previous equation:
$$
\sum_i w_i \, \mu - \mu = \mu \, \sum_i w_i  - \mu = 0 \Rightarrow \\
\sum_i w_i = 1
$$

Finally we can formulate the following optimization problem by minimizing the variance:

$$
\begin{aligned}
\min_{\mathbf{W}} \, Var [\epsilon_0 ] &= E[(\epsilon_0 - E [\epsilon_0])^2] \, ,\quad \text{subject to} \\
\mathbf{1}^T \, \mathbf{W} &= 1
\end{aligned}
$$

The solution is found by solving the *ordinary kriging* system:

$$
\begin{bmatrix} \mathbf{C}_{x_i,x_0} \\ 1 \end{bmatrix} =
\begin{bmatrix} \mathbf{C}_{x_i,x_j} & \mathbf{1} \\ \mathbf{1}^T & 0 \end{bmatrix} \, \begin{bmatrix} \mathbf{W} \\ \mu \end{bmatrix}
$$

where the covariance matrices are:

$$
\begin{aligned}
\mathbf{C}_{x_i,x_0} &= \begin{bmatrix} Cov(x_1,x_0) & Cov(x_2,x_0) & \ldots & Cov(x_N, x_0) \end{bmatrix}^T \\ \\
\mathbf{C}_{x_i,x_j} &= \begin{bmatrix}
Var(x_1) & Cov(x_1,x_2) & \ldots & Cov(x_1, x_N) \\
Cov(x_2, x_1) & Var(x_2) & \ldots & Cov(x_2, x_N) \\
\vdots & \vdots & \ddots & \vdots \\
Cov(x_N, x_1) & Cov(x_N,x_2) & \ldots & Var(x_N) \\
\end{bmatrix}
\end{aligned}
$$

In order to be able to solve the kriging system, it is critical to make an assumption about the shape of the covariance function $Cov(x_i,x_j) = Cov(Z(x_i), Z(x_j))$.

This is often done, by assuming the covariance function to only depend on the distance between sampling points. From sets of samples $\{x_i, x_j\}$ with similar distances grouped into bins, the variance of samples in each bin can be computed. The variance as a function of distance computed in this way is known as the *empirical semivariogram*. The empirical semivariogram is often parametrized as some form of exponential, which in turn can evaluated to obtain an estimate of all elements in the covariance matrix.

The covariance function need not, however, be estimated from the empirical semivariogram, nor does it have to be isotropic (i.e. depend only on distance). Prior knowledge about the nature of the stochastic process, might allow one to assume different forms of the covariance function.

#### Kriging implementation details
In the current implementation of the geoid fitting operator, we adopt the same form of the covariance function, as is used in the well established *Gravsoft* software package:

$$
Cov(s) = C_0 \Big(1 + \frac{s}{\alpha}\Big) \exp{\frac{-s}{\alpha}}
$$

where $s$ is the distance between points $x_i$ and $x_j$, $\alpha$ is a spatial scale parameter, and $C_0$ is the noise level, which is estimated as the variance of all the samples. In the terminology of semivariograms, $\alpha$ corresponds to the range-parameter, while $C_0$ roughly corresponds to the sill.

The distances $s$ are computed as Euclidean distances on the ellipsoid. That is, the points' geographic coordinates, with heights set to $0$, are transformed to geocentric coordinates, before distances are computed. The reason heights are set to 0, is because, at two points located in the same geographical location, but at different heights, we should still "observe" the same geoid undulation. Thus, there should be perfect correlation between observations at these points.

The geoid fit operator lets users set the "half-life" of the covariance function $s_½$ instead of $\alpha$. Their relation is given by the solution to $½Cov(0) = Cov(s_{½}) \Rightarrow s_½\approx \alpha / 0.595$.

Furthermore, in order to account for observation errors, the covariance matrix $\mathbf{C}_{x_i,x_j}$ is modified, by adding prior estimates of the observation variances to the diagonal:

$$
\mathbf{C}_{x_i,x_j} =
\begin{bmatrix}
C_0 & Cov(x_1, x_2) & \ldots & Cov(x_1, x_n) \\
Cov(x_2, x_1) & C_0 & \ldots & Cov(x_2, x_n) \\
\vdots & \vdots & \ddots & \vdots \\
Cov(x_n, x_1) & Cov(x_n, x_2) & \ldots  &C_0
\end{bmatrix} +
\begin{bmatrix} Var(x_1) & 0 & \ldots & 0 \\
 0 & Var(x_2) & \ldots & 0 \\
 \vdots & \vdots & \ddots & \vdots \\
  0 & 0 & \ldots & Var(x_N) \\
\end{bmatrix}
$$

As prior variance estimates $Var(x_i)$, the inverse source coordinates' weights are used.

Furthermore, it is possible to set a lower bound $\sigma_{min}$ on the prior variances $Var(x_i)$ and the total variance $C_0$. The value is set with the input parameter `stddev_minimum`.
This has the effect that $C_0 \geq \sigma^2_{min}$ and $Var(x_i) \geq \sigma^2_{min}$ and that the diagonal $C_{x_i,x_i} \geq 2\,\sigma^2_{min}$. This can be a useful tuning parameter.

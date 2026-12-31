"""Boundary tests for engineering solvers' physical and numeric inputs."""

import math

import pytest

from spark.engineering import (
    EngineeringError,
    aabb_clash_check,
    cable_ampacity,
    npv_euac,
    short_circuit_current,
    sim_error_metrics,
    steel_tension_lrfd,
    terzaghi_bearing,
)


def test_steel_tension_rejects_net_area_above_gross_area():
    with pytest.raises(EngineeringError, match="net area"):
        steel_tension_lrfd(
            Ag=0.01, An=0.011, Fu=450e6, Fy=350e6, U=0.9, Tu=50e3
        )


def test_steel_tension_rejects_shear_lag_factor_above_one():
    with pytest.raises(EngineeringError, match="shear-lag"):
        steel_tension_lrfd(
            Ag=0.01, An=0.009, Fu=450e6, Fy=350e6, U=1.01, Tu=50e3
        )


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_sim_error_metrics_rejects_non_finite_observations(bad):
    with pytest.raises(EngineeringError, match="finite numbers"):
        sim_error_metrics([1.0, bad], [1.0, 1.1])


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_sim_error_metrics_rejects_non_finite_predictions(bad):
    with pytest.raises(EngineeringError, match="finite numbers"):
        sim_error_metrics([1.0, 1.1], [1.0, bad])


def test_sim_error_metrics_uses_null_when_relative_scale_is_zero():
    result = sim_error_metrics([0.0, 0.0], [1.0, -1.0])
    assert result["rel_rmse"] is None
    assert result["verdict"] == "no_relative_scale"
    assert math.isfinite(result["rmse"])


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_aabb_clash_check_rejects_non_finite_coordinates(bad):
    boxes = [
        {"name": "A", "x0": 0, "y0": 0, "z0": 0, "x1": 1, "y1": 1, "z1": 1},
        {"name": "B", "x0": bad, "y0": 0, "z0": 0, "x1": 2, "y1": 1, "z1": 1},
    ]
    with pytest.raises(EngineeringError, match="finite numeric coordinates"):
        aabb_clash_check(boxes)


def test_aabb_clash_check_rejects_negative_or_non_finite_clearance():
    boxes = [{"x0": 0, "y0": 0, "z0": 0, "x1": 1, "y1": 1, "z1": 1}]
    for bad in (-0.1, math.nan, math.inf):
        with pytest.raises(EngineeringError, match="min_clearance"):
            aabb_clash_check(boxes, min_clearance=bad)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_npv_euac_rejects_non_finite_cash_flows(bad):
    with pytest.raises(EngineeringError, match="finite numbers"):
        npv_euac(C0=bad, A=10.0, S=2.0, r=0.05, n=20)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_terzaghi_bearing_rejects_non_finite_phi_and_soil_parameters(bad):
    with pytest.raises(EngineeringError):
        terzaghi_bearing(
            c=bad, q_sur=20.0, gamma=18_000.0, B=2.0,
            phi_deg=30.0, q_applied=100_000.0,
        )
    with pytest.raises(EngineeringError, match="phi_deg"):
        terzaghi_bearing(
            c=10_000.0, q_sur=20_000.0, gamma=18_000.0, B=2.0,
            phi_deg=bad, q_applied=100_000.0,
        )


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_cable_ampacity_rejects_non_finite_derating_factors(bad):
    with pytest.raises(EngineeringError, match="positive finite"):
        cable_ampacity(
            I_load=100.0, I_base=150.0, f_cont=1.25, f_temp=bad, f_adj=0.8
        )


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_short_circuit_current_rejects_non_finite_xr(bad):
    with pytest.raises(EngineeringError, match="positive finite"):
        short_circuit_current(V_LL=13_800.0, Z=0.2, xr=bad)

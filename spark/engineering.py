"""Deterministic engineering tools across the four PLE disciplines.

Every function computes in SI from validated inputs and returns a dict of
SI outputs; ``TOOLS`` registers each one with the dimensions of its
parameters, example units for the model, its output dimensions, the named
formulas, and the assumptions the result rests on. The worker exposes
these through the ``solve_engineering`` tool, and every result is checked
by an independent method in :mod:`spark.engverify` before it is labeled
``verified``.

Golden values for the engineering solvers (hand-checked) live in
``tests/test_engineering.py``.
"""

import math


class EngineeringError(ValueError):
    """Raised for physically invalid inputs (non-positive, out of range)."""


G = 9.81  # standard gravity, m/s^2

# Dimension tuples over (L, M, T, A) — see spark.units.
LEN = (1, 0, 0, 0)
FORCE = (1, 1, -2, 0)
STRESS = (-1, 1, -2, 0)
MOMENT = (2, 1, -2, 0)
POWER = (2, 1, -3, 0)
VOLUME = (3, 0, 0, 0)
TIME = (0, 0, 1, 0)
FLOW = (3, 0, -1, 0)
VEL = (1, 0, -1, 0)
DIMLESS = (0, 0, 0, 0)
MASS = (0, 1, 0, 0)
VOLT = (2, 1, -3, -1)
AMP = (0, 0, 0, 1)
RHO = (-3, 1, 0, 0)
MU = (-1, 1, -1, 0)
RES_PER_LEN = (1, 1, -3, -2)
RES = (2, 1, -3, -2)  # ohm
AREA = (2, 0, 0, 0)
UNIT_WT = (-2, 1, -2, 0)
FORCE_PER_LEN = (0, 1, -2, 0)
MOMENT_PER_LEN = (1, 1, -2, 0)


def _pos(**kw):
    """Validates that every named argument is positive and finite.

  Args:
    **kw: Parameter names mapped to values.

  Raises:
    EngineeringError: Naming the first offending parameter.
  """
    for k, v in kw.items():
        if not (v > 0) or math.isnan(v) or math.isinf(v):
            raise EngineeringError(
                "parameter %s must be positive finite, got %r" % (k, v)
            )


def beam_udl(w, L, E, I):
    """Simply supported beam under a uniformly distributed load."""
    _pos(w=w, L=L, E=E, I=I)
    R = w * L / 2.0
    return {
        "R_A": R,
        "R_B": R,
        "M_max": w * L ** 2 / 8.0,
        "delta_max": 5.0 * w * L ** 4 / (384.0 * E * I),
    }


def column_buckling(E, I, L, K):
    """Euler critical load of an elastic column with effective length K·L."""
    _pos(E=E, I=I, L=L, K=K)
    Le = K * L
    return {"P_cr": math.pi ** 2 * E * I / Le ** 2, "L_eff": Le}


def manning_channel(b, y, n, S):
    """Uniform flow in a rectangular channel by Manning's equation."""
    _pos(b=b, y=y, n=n, S=S)
    A = b * y
    P = b + 2.0 * y
    Rh = A / P
    Q = A * Rh ** (2.0 / 3.0) * math.sqrt(S) / n
    v = Q / A
    return {"Q": Q, "v": v, "R_h": Rh, "Fr": v / math.sqrt(G * y)}


def concrete_takeoff(L, W, t, waste):
    """Concrete quantities for a slab: volumes and a 1:2:4 nominal mix."""
    _pos(L=L, W=W, t=t)
    if not (0.0 <= waste < 1.0):
        raise EngineeringError("waste fraction must be in [0,1)")
    Vwet = L * W * t * (1.0 + waste)
    Vdry = 1.54 * Vwet
    cv = Vdry / 7.0
    ckg = cv * 1440.0
    return {
        "V_wet": Vwet,
        "V_dry": Vdry,
        "cement_m3": cv,
        "sand_m3": 2.0 * Vdry / 7.0,
        "aggregate_m3": 4.0 * Vdry / 7.0,
        "cement_kg": ckg,
        "cement_bags_50kg": float(math.ceil(ckg / 50.0)),
    }


def three_phase_power(V_LL, I, pf):
    """Balanced three-phase apparent/active/reactive power."""
    _pos(V_LL=V_LL, I=I)
    if not (0.0 < pf <= 1.0):
        raise EngineeringError("pf must be in (0,1]")
    S = math.sqrt(3.0) * V_LL * I
    return {"P": S * pf, "Q": S * math.sin(math.acos(pf)), "S": S}


def voltage_drop(V_LL, I, pf, L, R_p, X_p):
    """Three-phase voltage drop over a feeder with per-length impedances."""
    _pos(V_LL=V_LL, I=I, L=L)
    if not (0.0 < pf <= 1.0):
        raise EngineeringError("pf must be in (0,1]")
    if R_p < 0 or X_p < 0:
        raise EngineeringError("R_p/X_p must be >= 0")
    Zr, Zi = R_p * L, X_p * L
    dV = math.sqrt(3.0) * I * (Zr * pf + Zi * math.sqrt(1.0 - pf * pf))
    return {"dV": dV, "drop_frac": dV / V_LL}


def pump_power(Q, H, rho, eta):
    """Hydraulic and shaft power of a pump moving an incompressible fluid."""
    _pos(Q=Q, H=H, rho=rho)
    if not (0.0 < eta <= 1.0):
        raise EngineeringError("eta must be in (0,1]")
    Ph = rho * G * Q * H
    return {"P_hydraulic": Ph, "P_shaft": Ph / eta}


def pipe_headloss(D, L, Q, rho, mu, eps):
    """Darcy friction head loss in a full circular pipe."""
    _pos(D=D, L=L, Q=Q, rho=rho, mu=mu)
    if eps < 0:
        raise EngineeringError("eps must be >= 0")
    A = math.pi * D * D / 4.0
    v = Q / A
    Re = rho * v * D / mu
    if Re < 2300.0:
        f = 64.0 / Re
        regime = "laminar"
    else:
        f = 0.25 / (math.log10(eps / (3.7 * D) + 5.74 / Re ** 0.9)) ** 2
        regime = "turbulent"
    result = {
        "v": v,
        "Re": Re,
        "f": f,
        "h_f": f * (L / D) * v * v / (2.0 * G),
        "regime": regime,
    }
    if 2300.0 <= Re <= 4000.0:
        result["warning"] = (
            "transitional Reynolds number (2300-4000); Swamee-Jain friction "
            "factor carries higher uncertainty"
        )
    return result




def lmtd_heat_exchanger(m_dot, cp, T_h_in, T_h_out, T_c_in, T_c_out, U,
                        counterflow=1.0):
    """Heat exchanger sizing using LMTD and energy balance Q = m_dot*cp*dT."""
    _pos(m_dot=m_dot, cp=cp, U=U)
    dT_h = T_h_in - T_h_out
    if dT_h <= 0 or (T_c_out - T_c_in) <= 0:
        raise EngineeringError("hot fluid must cool and cold fluid must heat")
    if float(counterflow) >= 0.5:
        dt1, dt2 = T_h_in - T_c_out, T_h_out - T_c_in
    else:
        dt1, dt2 = T_h_in - T_c_in, T_h_out - T_c_out
    if dt1 <= 0 or dt2 <= 0:
        raise EngineeringError("temperature cross detected: terminal dT must be > 0")
    if abs(dt1 - dt2) < 1e-9:
        lmtd = dt1
    else:
        lmtd = (dt1 - dt2) / math.log(dt1 / dt2)
    Q = m_dot * cp * dT_h
    UA = Q / lmtd
    return {"Q": Q, "LMTD": lmtd, "UA": UA, "A_req": UA / U}


def duct_friction_loss(a, b, L, Q, rho, mu, eps):
    """Rectangular HVAC duct loss via Huebscher D_e and Darcy-Weisbach."""
    _pos(a=a, b=b, L=L, Q=Q, rho=rho, mu=mu)
    if eps < 0:
        raise EngineeringError("eps must be >= 0")
    De = 1.30 * ((a * b) ** 0.625) / ((a + b) ** 0.25)
    A = a * b
    v = Q / A
    # Huebscher's D_eq is an equal-friction diameter at the same flow, so
    # friction uses the velocity in that equivalent round duct.
    v_eq = Q / (math.pi * De * De / 4.0)
    Re = rho * v_eq * De / mu
    if Re < 2300.0:
        f = 64.0 / Re
        regime = "laminar"
    else:
        f = 0.25 / (math.log10(eps / (3.7 * De) + 5.74 / Re ** 0.9)) ** 2
        regime = "turbulent"
    dP = f * (L / De) * (rho * v_eq * v_eq / 2.0)
    return {"D_eq": De, "v": v, "Re": Re, "f": f, "dP": dP, "regime": regime}


def steel_tension_lrfd(Ag, An, Fu, Fy, U, Tu):
    """AISC 360-style LRFD steel tension capacity (yielding vs rupture)."""
    _pos(Ag=Ag, An=An, Fu=Fu, Fy=Fy, U=U)
    if An > Ag:
        raise EngineeringError("net area An must be <= gross area Ag")
    if U > 1.0:
        raise EngineeringError("shear-lag factor U must be <= 1")
    if Tu < 0:
        raise EngineeringError("factored demand Tu must be >= 0")
    phi_Ty = 0.90 * Fy * Ag
    phi_Tr = 0.75 * Fu * (U * An)
    cap = min(phi_Ty, phi_Tr)
    mode = "yielding" if phi_Ty <= phi_Tr else "rupture"
    return {
        "phi_Pn_yield": phi_Ty,
        "phi_Pn_rupture": phi_Tr,
        "phi_Pn": cap,
        "dc_ratio": Tu / cap,
        "governing": mode,
        "passes": Tu <= cap,
    }


def aabb_clash_check(boxes, min_clearance=0.0, tolerance=0.001,
                     mode="euclidean"):
    """Checks pairwise 3D AABB clashes and clearance violations for MEP/BIM routing.

  Each box is a dict ``{"name", "x0", "y0", "z0", "x1", "y1", "z1"}`` (in metres).
  A hard clash needs overlap on every axis greater than `tolerance` (metres).
  """
    try:
        tol = float(tolerance)
    except (TypeError, ValueError, OverflowError) as exc:
        raise EngineeringError("tolerance must be a finite non-negative number") from exc
    if not math.isfinite(tol) or tol < 0.0:
        raise EngineeringError("tolerance must be a finite non-negative number")
    try:
        clr = float(min_clearance)
    except (TypeError, ValueError, OverflowError) as exc:
        raise EngineeringError("min_clearance must be a finite non-negative number") from exc
    if not math.isfinite(clr) or clr < 0.0:
        raise EngineeringError("min_clearance must be a finite non-negative number")
    mode = str(mode or "euclidean").strip().lower()
    if mode not in ("euclidean", "axis", "facing"):
        raise EngineeringError("mode must be euclidean, axis, or facing")
    norm = []
    for index, b in enumerate(boxes):
        if not isinstance(b, dict):
            raise EngineeringError("each box must be an object")
        try:
            coords = [float(b[key]) for key in ("x0", "y0", "z0", "x1", "y1", "z1")]
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise EngineeringError(
                "box %d must provide six finite numeric coordinates" % index
            ) from exc
        if not all(math.isfinite(value) for value in coords):
            raise EngineeringError(
                "box %d must provide six finite numeric coordinates" % index
            )
        x0, y0, z0, x1, y1, z1 = coords
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        z0, z1 = sorted((z0, z1))
        norm.append((str(b.get("name", "?")), x0, y0, z0, x1, y1, z1))
    clashes = []
    min_gap = float("inf")
    for i in range(len(norm)):
        n1, ax0, ay0, az0, ax1, ay1, az1 = norm[i]
        for j in range(i + 1, len(norm)):
            n2, bx0, by0, bz0, bx1, by1, bz1 = norm[j]
            gx = max(bx0 - ax1, ax0 - bx1, 0.0)
            gy = max(by0 - ay1, ay0 - by1, 0.0)
            gz = max(bz0 - az1, az0 - bz1, 0.0)
            gap = math.sqrt(gx * gx + gy * gy + gz * gz)
            if mode == "axis":
                gap = max(gx, gy, gz)
            elif mode == "facing":
                apart = [g for g in (gx, gy, gz) if g > 0.0]
                gap = float("inf") if len(apart) > 1 else max(gx, gy, gz)
            min_gap = min(min_gap, gap)
            overlap = min(min(ax1, bx1) - max(ax0, bx0),
                          min(ay1, by1) - max(ay0, by0),
                          min(az1, bz1) - max(az0, bz0))
            hard = overlap > tol
            if hard or gap < clr:
                clashes.append({
                    "a": n1, "b": n2,
                    "kind": "hard_clash" if hard else "clearance_violation",
                    "gap_m": round(gap, 4),
                })
    return {
        "boxes_checked": len(norm),
        "clash_count": len(clashes),
        "min_gap_m": None if min_gap == float("inf") else round(min_gap, 4),
        "clashes": clashes,
        "ok": len(clashes) == 0,
    }


def cantilever_udl(w, L, E, I):
    """Cantilever (fixed-free) beam under a uniformly distributed load."""
    _pos(w=w, L=L, E=E, I=I)
    return {
        "R_fixed": w * L,
        "M_fixed": w * L ** 2 / 2.0,
        "delta_free": w * L ** 4 / (8.0 * E * I),
    }


def beam_point(P, L, E, I, a):
    """Simply supported beam with a point load at distance ``a`` from A."""
    _pos(P=P, L=L, E=E, I=I, a=a)
    if a >= L:
        raise EngineeringError(
            "load position a must be inside the span (a < L)"
        )
    b = L - a
    return {
        "R_A": P * b / L,
        "R_B": P * a / L,
        "M_max": P * a * b / L,
        "delta_load": P * a ** 2 * b ** 2 / (3.0 * L * E * I),
    }


def hydrostatic_wall(rho, b, h):
    """Hydrostatic force and centre of pressure on a vertical wall."""
    _pos(rho=rho, b=b, h=h)
    return {
        "F_total": rho * G * b * h ** 2 / 2.0,
        "y_cp": 2.0 * h / 3.0,
        "M_base": rho * G * b * h ** 3 / 6.0,
    }


def orifice_flow(Cd, D, H):
    """Sharp-edged orifice discharge under a constant head."""
    _pos(Cd=Cd, D=D, H=H)
    if Cd > 1.0:
        raise EngineeringError("discharge coefficient Cd must be <= 1")
    A = math.pi * D ** 2 / 4.0
    v_ideal = math.sqrt(2.0 * G * H)
    return {
        "A": A,
        "v_ideal": v_ideal,
        "Q": Cd * A * v_ideal,
        "v_jet": Cd * v_ideal,
    }


def feeder_losses(I, L, R_p, V_LL, pf):
    """Three-phase feeder resistive losses and their delivered share."""
    _pos(I=I, L=L, R_p=R_p, V_LL=V_LL)
    if not (0.0 < pf <= 1.0):
        raise EngineeringError("pf must be in (0,1]")
    loss = 3.0 * I * I * (R_p * L)
    delivered = math.sqrt(3.0) * V_LL * I * pf
    return {
        "P_loss": loss,
        "P_delivered": delivered,
        "loss_frac": loss / delivered,
    }


def npv_euac(C0, A, S, r, n):
    """Lifecycle present worth (cost) and equivalent uniform annual cost."""
    if not all(math.isfinite(float(value)) for value in (C0, A, S)):
        raise EngineeringError("C0, A, and S must be finite numbers")
    if C0 < 0 or A < 0 or S < 0:
        raise EngineeringError("C0, A, and S must be non-negative")
    if not (0.0 <= r < 1.0):
        raise EngineeringError("r must satisfy 0 <= r < 1")
    _pos(n=n)
    if r == 0.0:
        pvf = float(n)
        crf = 1.0 / float(n)
        disc = 1.0
    else:
        # Numerically stable form: expm1/log1p keep pvf and crf accurate for
        # tiny rates where (1+r)**n would round to 1.0 (pvf must approach n,
        # not collapse to 0).
        log_disc = n * math.log1p(r)
        try:
            disc = math.exp(log_disc)
            disc_minus_1 = math.expm1(log_disc)
        except OverflowError as exc:
            raise EngineeringError(
                "r and n produce a discount factor beyond the float range;"
                " reduce n or r"
            ) from exc
        pvf = disc_minus_1 / (r * disc)
        if disc_minus_1 == 0.0:
            # unreachable for validated r > 0 (expm1 underflow guard only)
            crf = 1.0 / float(n)
        else:
            crf = r * disc / disc_minus_1
    npv_cost = C0 + A * pvf - S / disc
    euac = npv_cost * crf
    return {"pv_factor": pvf, "crf": crf, "npv_cost": npv_cost, "euac": euac}


def rankine_earth_pressure(gamma, H, phi_deg):
    """Rankine active/passive lateral earth pressure on a vertical wall (per m)."""
    _pos(gamma=gamma, H=H)
    if not (0.0 < phi_deg < 60.0):
        raise EngineeringError("phi_deg must satisfy 0 < phi_deg < 60")
    half = math.radians(phi_deg) / 2.0
    qtr = math.pi / 4.0
    K_a = math.tan(qtr - half) ** 2
    K_p = math.tan(qtr + half) ** 2
    P_a = 0.5 * K_a * gamma * H ** 2
    P_p = 0.5 * K_p * gamma * H ** 2
    y_bar = H / 3.0
    M_base_active = P_a * y_bar
    return {
        "K_a": K_a,
        "K_p": K_p,
        "P_a": P_a,
        "P_p": P_p,
        "y_bar": y_bar,
        "M_base_active": M_base_active,
    }


def weir_discharge(C_w, L, H):
    """Rectangular weir discharge Q = C_w * L * H^(3/2) (SI units)."""
    _pos(C_w=C_w, L=L, H=H)
    Q = C_w * L * (H ** 1.5)
    q_unit = Q / L
    H_crit_broad = (2.0 / 3.0) * H
    return {"Q": Q, "q_unit": q_unit, "H_crit_broad": H_crit_broad}


def fds_mesh_ratio(Q_kW, dx, rho, cp, T_inf):
    """FDS characteristic fire diameter D* and resolution ratio D*/dx."""
    _pos(Q_kW=Q_kW, dx=dx, rho=rho, cp=cp, T_inf=T_inf)
    cp_kJ = cp / 1000.0
    D_star = (Q_kW / (rho * cp_kJ * T_inf * math.sqrt(G))) ** 0.4
    ratio = D_star / dx
    out = {"D_star": D_star, "ratio": ratio}
    warnings = []
    if T_inf < 150.0:
        warnings.append(
            f"T_inf={T_inf} looks like Celsius rather than Kelvin; pass ambient temperature in K (e.g. 293.15)"
        )
    if cp < 100.0:
        warnings.append(
            f"cp={cp} looks like kJ/(kg*K) rather than J/(kg*K); pass specific heat in J/(kg*K) (e.g. 1005)"
        )
    if warnings:
        out["warning"] = "; ".join(warnings)
    return out


def terzaghi_bearing(c, q_sur, gamma, B, phi_deg, q_applied):
    """Strip-footing ultimate bearing capacity and safety factor.

    Uses the Prandtl/Reissner closed forms for ``Nq`` and ``Nc``
    (``Nq = e^(pi*tan(phi))*tan^2(45+phi/2)``, ``Nc = (Nq-1)/tan(phi)``,
    continuous limit ``Nc = pi + 2 ≈ 5.1416`` at ``phi = 0``) and Vesic's
    approximation ``N_gamma = 2*(Nq+1)*tan(phi)``. Retained under the
    ``terzaghi_bearing`` tool name for API compatibility.
    """
    if not math.isfinite(float(phi_deg)) or phi_deg < 0.0 or phi_deg >= 45.0:
        raise EngineeringError(
            "phi_deg must be finite and in [0, 45) for the Terzaghi solution"
        )
    _pos(gamma=gamma, B=B, q_applied=q_applied)
    if not all(math.isfinite(float(value)) for value in (c, q_sur)):
        raise EngineeringError("c and q_sur must be finite numbers")
    if c < 0.0 or q_sur < 0.0:
        raise EngineeringError("c and q_sur must be >= 0")
    if phi_deg < 1e-12:
        n_c, n_q, n_g = math.pi + 2.0, 1.0, 0.0
    else:
        t = math.tan(math.radians(phi_deg))
        n_q = math.exp(math.pi * t) * math.tan(math.radians(45.0 + phi_deg / 2.0)) ** 2
        n_c = (n_q - 1.0) / t
        n_g = 2.0 * (n_q + 1.0) * t
    q_ult = c * n_c + q_sur * n_q + 0.5 * gamma * B * n_g
    return {
        "N_c": n_c,
        "N_q": n_q,
        "N_gamma": n_g,
        "q_ult": q_ult,
        "q_net": q_ult - q_sur,
        "FS": q_ult / q_applied,
    }


def consolidation_settlement(Cc, e0, H, sigma0, d_sigma):
    """Primary 1D consolidation settlement of a clay layer.

  ``S = Cc*H/(1+e0)*log10((sigma0+d_sigma)/sigma0)`` for normally
  consolidated clay under a stress increase ``d_sigma``.
  """
    _pos(Cc=Cc, e0=e0, H=H, sigma0=sigma0, d_sigma=d_sigma)
    ratio = (sigma0 + d_sigma) / sigma0
    s = Cc * H / (1.0 + e0) * math.log10(ratio)
    return {"S": s, "strain": s / H}


def diaphragm_force(wpx, SDS, Ie, C_sd):
    """ASCE 7 seismic diaphragm design force with the code envelope.

    ``Fpx = C_sd*wpx``, clamped to the ASCE 7 §12.10.1.1 envelope
    ``0.2*SDS*Ie <= Fpx/wpx <= 0.4*SDS*Ie`` (Eqs. 12.10-2 and 12.10-3);
    the governing case is named.
    """
    _pos(wpx=wpx, SDS=SDS, Ie=Ie, C_sd=C_sd)
    c_min = 0.2 * SDS * Ie
    c_max = 0.4 * SDS * Ie
    c_used = min(max(C_sd, c_min), c_max)
    if C_sd < c_min:
        governing = "min_envelope"
    elif C_sd > c_max:
        governing = "max_envelope"
    else:
        governing = "computed"
    return {
        "Fpx": c_used * wpx,
        "Cp": c_used,
        "Cp_min": c_min,
        "Cp_max": c_max,
        "governing": governing,
    }


def cable_ampacity(I_load, I_base, f_cont, f_temp, f_adj):
    """NEC-style cable sizing: continuous-load requirement vs derated capacity.

  ``required = f_cont*I_load`` and ``available = I_base*f_temp*f_adj``;
  the margin and utilization decide whether the conductor is adequate.
  """
    _pos(
        I_load=I_load,
        I_base=I_base,
        f_cont=f_cont,
        f_temp=f_temp,
        f_adj=f_adj,
    )
    required = f_cont * I_load
    available = I_base * f_temp * f_adj
    return {
        "required": required,
        "available": available,
        "margin": available - required,
        "utilization": required / available,
    }


def short_circuit_current(V_LL, Z, xr):
    """Three-phase symmetrical short-circuit current and first-cycle peak.

  ``I_sc = V_LL/(sqrt(3)*Z)``; the peak includes the DC-offset decay
  ``i_peak = sqrt(2)*I_sc*(1+exp(-pi/(X/R)))``.
  """
    _pos(V_LL=V_LL, Z=Z, xr=xr)
    i_sc = V_LL / (math.sqrt(3.0) * Z)
    i_peak = math.sqrt(2.0) * i_sc * (1.0 + math.exp(-math.pi / xr))
    return {"I_sc": i_sc, "I_peak": i_peak}


def sim_error_metrics(observed, predicted):
    """Convergence/error metrics for paired simulation runs (CFD/FDS grids).

  Returns RMSE, bias (mean predicted minus mean observed), MAE, the max
  absolute error, the count, and a relative RMSE verdict. If the mean
  absolute observed value is zero, relative RMSE is undefined and is returned
  as ``None`` with verdict ``no_relative_scale``. The invariants
  ``RMSE >= |bias|`` (Jensen) and ``max_abs >= RMSE`` are checked before
  returning, so a corrupted metric can never leave the function silently.
  """
    if len(observed) != len(predicted):
        raise EngineeringError(
            "observed and predicted must have equal length "
            "(%d vs %d)" % (len(observed), len(predicted))
        )
    n = len(observed)
    if n < 2:
        raise EngineeringError("at least 2 paired samples are required")
    try:
        obs = [float(value) for value in observed]
        pred = [float(value) for value in predicted]
    except (TypeError, ValueError, OverflowError) as exc:
        raise EngineeringError("observed and predicted values must be finite numbers") from exc
    if not all(math.isfinite(value) for value in obs + pred):
        raise EngineeringError("observed and predicted values must be finite numbers")
    err = [p - o for o, p in zip(obs, pred)]
    abs_err = [abs(e) for e in err]
    rmse = math.sqrt(sum(e * e for e in err) / n)
    bias = sum(err) / n
    mae = sum(abs_err) / n
    max_abs = max(abs_err)
    tol = 1e-9 * max(1.0, abs(bias), rmse, max_abs)
    if rmse < abs(bias) - tol or max_abs < rmse - tol:
        raise EngineeringError("metric invariants violated")
    mean_abs_obs = sum(abs(o) for o in obs) / n
    if not all(math.isfinite(value) for value in (rmse, bias, mae, max_abs, mean_abs_obs)):
        raise EngineeringError("error metrics overflowed the finite numeric range")
    rel = rmse / mean_abs_obs if mean_abs_obs > 0.0 else None
    if rel is None:
        verdict = "no_relative_scale"
    elif rel < 0.05:
        verdict = "converged"
    elif rel < 0.15:
        verdict = "marginal"
    else:
        verdict = "not_converged"
    return {
        "n": n,
        "rmse": rmse,
        "bias": bias,
        "mae": mae,
        "max_abs_err": max_abs,
        "rel_rmse": rel,
        "verdict": verdict,
    }



def detention_storage(Q_in, Q_out, t_duration):
    """Modified Rational constant-duration detention storage volume."""
    _pos(Q_in=Q_in, Q_out=Q_out, t_duration=t_duration)
    V_in = Q_in * t_duration
    V_out = Q_out * t_duration
    S_required = max(0.0, V_in - V_out)
    peak_reduction = max(0.0, 1.0 - Q_out / Q_in)
    return {
        "V_in": V_in,
        "V_out": V_out,
        "S_required": S_required,
        "peak_reduction": peak_reduction,
    }


def pv_backfeed(P_pv, V_LL, I_bus_rating, I_main_breaker, f_cont=1.25):
    """NEC 705.12(B)(3)(2) 120% busbar rule for three-phase PV backfeed."""
    _pos(
        P_pv=P_pv,
        V_LL=V_LL,
        I_bus_rating=I_bus_rating,
        I_main_breaker=I_main_breaker,
        f_cont=f_cont,
    )
    if f_cont < 1.0:
        raise EngineeringError("f_cont must be >= 1.0, got %r" % (f_cont,))
    I_inv = P_pv / (math.sqrt(3.0) * V_LL)
    I_pv_ocpd = f_cont * I_inv
    allowable_pv_ocpd = 1.20 * I_bus_rating - I_main_breaker
    bus_margin = allowable_pv_ocpd - I_pv_ocpd
    bus_utilization = (I_main_breaker + I_pv_ocpd) / (1.20 * I_bus_rating)
    return {
        "I_inv": I_inv,
        "I_pv_ocpd": I_pv_ocpd,
        "allowable_pv_ocpd": allowable_pv_ocpd,
        "bus_margin": bus_margin,
        "bus_utilization": bus_utilization,
    }


def trapezoidal_spillway(C_w, L, z, H):
    """Free unsubmerged sharp-crested trapezoidal weir discharge."""
    _pos(C_w=C_w, L=L, H=H)
    if not (z >= 0) or math.isnan(z) or math.isinf(z):
        raise EngineeringError("parameter z must be finite >= 0, got %r" % (z,))
    Q_rect = C_w * L * (H ** 1.5)
    # Sharp-crested weir velocity at height h above crest uses depth (H - h)
    # below the free surface: dQ = (3/2)*C_w*sqrt(H - h)*(L + 2*z*h) dh.
    # Integrating from h = 0 to H yields Q_sides = (4/5)*C_w*z*H^(5/2).
    Q_sides = 0.8 * C_w * z * (H ** 2.5)
    Q_total = Q_rect + Q_sides
    A_flow = (L + z * H) * H
    v_avg = Q_total / A_flow
    return {
        "Q_rect": Q_rect,
        "Q_sides": Q_sides,
        "Q_total": Q_total,
        "A_flow": A_flow,
        "v_avg": v_avg,
    }


TOOLS = {
    "beam_udl": {
        "discipline": "structural",
        "fn": beam_udl,
        "params": {"w": (0, 1, -2, 0), "L": LEN, "E": STRESS,
                   "I": (4, 0, 0, 0)},
        "example_units": {"w": "kN/m", "L": "m", "E": "GPa", "I": "m^4"},
        "outputs": {"R_A": FORCE, "R_B": FORCE, "M_max": MOMENT,
                    "delta_max": LEN},
        "formulas": ["R=wL/2", "M_max=wL^2/8", "delta_max=5wL^4/(384EI)"],
        "assumptions": ["simply supported beam",
                        "uniform load over full span",
                        "linear elastic, small deflection", "Euler-Bernoulli"],
    },
    "column_buckling": {
        "discipline": "structural",
        "fn": column_buckling,
        "params": {"E": STRESS, "I": (4, 0, 0, 0), "L": LEN, "K": DIMLESS},
        "example_units": {"E": "GPa", "I": "m^4", "L": "m", "K": ""},
        "outputs": {"P_cr": FORCE, "L_eff": LEN},
        "formulas": ["P_cr=pi^2 EI/(KL)^2"],
        "assumptions": ["ideal elastic Euler column",
                        "K effective length factor"],
    },
    "manning_channel": {
        "discipline": "civil",
        "fn": manning_channel,
        "params": {"b": LEN, "y": LEN, "n": DIMLESS, "S": DIMLESS},
        "example_units": {"b": "m", "y": "m", "n": "", "S": "m/km"},
        "outputs": {"Q": FLOW, "v": VEL, "R_h": LEN, "Fr": DIMLESS},
        "formulas": ["Q=(1/n) A R^(2/3) S^(1/2)"],
        "assumptions": ["rectangular prismatic channel",
                        "steady uniform flow", "n empirical in SI",
                        "S slope as fraction (m/m)"],
    },
    "concrete_takeoff": {
        "discipline": "civil",
        "fn": concrete_takeoff,
        "params": {"L": LEN, "W": LEN, "t": LEN, "waste": DIMLESS},
        "example_units": {"L": "m", "W": "m", "t": "m", "waste": "%"},
        "outputs": {"V_wet": VOLUME, "V_dry": VOLUME, "cement_m3": VOLUME,
                    "sand_m3": VOLUME, "aggregate_m3": VOLUME,
                    "cement_kg": MASS, "cement_bags_50kg": DIMLESS},
        "formulas": ["V_dry=1.54 V_wet", "mix 1:2:4 by volume",
                     "cement 1440 kg/m3, 50 kg bags"],
        "assumptions": ["nominal mix 1:2:4", "dry volume factor 1.54",
                        "waste as fraction of wet volume"],
    },
    "three_phase_power": {
        "discipline": "electrical",
        "fn": three_phase_power,
        "params": {"V_LL": VOLT, "I": AMP, "pf": DIMLESS},
        "example_units": {"V_LL": "V", "I": "A", "pf": ""},
        "outputs": {"P": POWER, "Q": POWER, "S": POWER},
        "formulas": ["S=sqrt(3) V_LL I", "P=S pf", "Q=S sin(acos(pf))"],
        "assumptions": ["balanced three phase", "sinusoidal"],
    },
    "voltage_drop": {
        "discipline": "electrical",
        "fn": voltage_drop,
        "params": {"V_LL": VOLT, "I": AMP, "pf": DIMLESS, "L": LEN,
                   "R_p": RES_PER_LEN, "X_p": RES_PER_LEN},
        "example_units": {"V_LL": "V", "I": "A", "pf": "", "L": "m",
                          "R_p": "ohm/km", "X_p": "ohm/km"},
        "outputs": {"dV": VOLT, "drop_frac": DIMLESS},
        "formulas": ["dV=sqrt(3) I (R cosphi + X sinphi) L"],
        "assumptions": ["balanced three phase",
                        "approximate in-phase drop",
                        "R_p, X_p per metre per phase"],
    },
    "pump_power": {
        "discipline": "mechanical",
        "fn": pump_power,
        "params": {"Q": FLOW, "H": LEN, "rho": RHO, "eta": DIMLESS},
        "example_units": {"Q": "m^3/s", "H": "m", "rho": "kg/m^3",
                          "eta": ""},
        "outputs": {"P_hydraulic": POWER, "P_shaft": POWER},
        "formulas": ["P_h=rho g Q H", "P_shaft=P_h/eta"],
        "assumptions": ["incompressible fluid",
                        "eta overall pump efficiency"],
    },
    "lmtd_heat_exchanger": {
        "discipline": "mechanical",
        "fn": lmtd_heat_exchanger,
        "params": {"m_dot": (0, 1, -1, 0), "cp": (2, 0, -2, 0),
                   "T_h_in": DIMLESS, "T_h_out": DIMLESS,
                   "T_c_in": DIMLESS, "T_c_out": DIMLESS,
                   "U": (0, 1, -3, 0), "counterflow": DIMLESS},
        "example_units": {"m_dot": "kg/s", "cp": "J/kg", "T_h_in": "",
                          "T_h_out": "", "T_c_in": "", "T_c_out": "",
                          "U": "W/m^2", "counterflow": ""},
        "outputs": {"Q": POWER, "LMTD": DIMLESS, "UA": POWER, "A_req": (2, 0, 0, 0)},
        "formulas": ["Q=m_dot*cp*(T_h_in-T_h_out)", "LMTD=(dT1-dT2)/ln(dT1/dT2)", "A=Q/(U*LMTD)"],
        "assumptions": ["steady-state adiabatic exchanger", "constant cp and U", "1=counterflow, 0=parallel"],
    },
    "duct_friction_loss": {
        "discipline": "mechanical",
        "fn": duct_friction_loss,
        "params": {"a": LEN, "b": LEN, "L": LEN, "Q": FLOW,
                   "rho": RHO, "mu": MU, "eps": LEN},
        "example_units": {"a": "m", "b": "m", "L": "m", "Q": "m^3/s",
                          "rho": "kg/m^3", "mu": "cP", "eps": "mm"},
        "outputs": {"D_eq": LEN, "v": VEL, "Re": DIMLESS, "f": DIMLESS, "dP": STRESS},
        "formulas": ["D_eq=1.30*(ab)^0.625/(a+b)^0.25", "v_eq=Q/(pi*D_eq^2/4)", "dP=f*(L/D_eq)*(rho*v_eq^2/2)"],
        "assumptions": ["Huebscher equivalent circular diameter", "Darcy-Weisbach friction"],
    },
    "steel_tension_lrfd": {
        "discipline": "structural",
        "fn": steel_tension_lrfd,
        "params": {"Ag": (2, 0, 0, 0), "An": (2, 0, 0, 0),
                   "Fu": STRESS, "Fy": STRESS, "U": DIMLESS, "Tu": FORCE},
        "example_units": {"Ag": "m^2", "An": "m^2", "Fu": "MPa",
                          "Fy": "MPa", "U": "", "Tu": "kN"},
        "outputs": {"phi_Pn_yield": FORCE, "phi_Pn_rupture": FORCE,
                    "phi_Pn": FORCE, "dc_ratio": DIMLESS},
        "formulas": ["phi*Pn_y=0.90*Fy*Ag", "phi*Pn_r=0.75*Fu*U*An"],
        "assumptions": ["AISC 360 LRFD tension yielding and rupture limit states"],
    },
    "pipe_headloss": {
        "discipline": "mechanical",
        "fn": pipe_headloss,
        "params": {"D": LEN, "L": LEN, "Q": FLOW, "rho": RHO, "mu": MU,
                   "eps": LEN},
        "example_units": {"D": "m", "L": "m", "Q": "m^3/s",
                          "rho": "kg/m^3", "mu": "cP", "eps": "mm"},
        "outputs": {"v": VEL, "Re": DIMLESS, "f": DIMLESS, "h_f": LEN},
        "formulas": ["Re=rho v D/mu", "f=64/Re (laminar)",
                     "Swamee-Jain (turbulent)", "h_f=f (L/D) v^2/(2g)"],
        "assumptions": ["circular full pipe", "Darcy friction factor",
                        "steady flow"],
    },
    "cantilever_udl": {
        "discipline": "structural",
        "fn": cantilever_udl,
        "params": {"w": (0, 1, -2, 0), "L": LEN, "E": STRESS,
                   "I": (4, 0, 0, 0)},
        "example_units": {"w": "kN/m", "L": "m", "E": "GPa", "I": "m^4"},
        "outputs": {"R_fixed": FORCE, "M_fixed": MOMENT,
                    "delta_free": LEN},
        "formulas": ["R=wL", "M_fixed=wL^2/2", "delta_free=wL^4/(8EI)"],
        "assumptions": ["cantilever fixed at one end",
                        "uniform load over the full span",
                        "linear elastic, small deflection",
                        "deflection reported at the free end"],
    },
    "beam_point": {
        "discipline": "structural",
        "fn": beam_point,
        "params": {"P": FORCE, "L": LEN, "E": STRESS, "I": (4, 0, 0, 0),
                   "a": LEN},
        "example_units": {"P": "kN", "L": "m", "E": "GPa", "I": "m^4",
                          "a": "m"},
        "outputs": {"R_A": FORCE, "R_B": FORCE, "M_max": MOMENT,
                    "delta_load": LEN},
        "formulas": ["R_A=Pb/L", "R_B=Pa/L", "M_max=Pab/L",
                     "delta_load=Pa^2b^2/(3LEI)"],
        "assumptions": ["simply supported beam",
                        "point load inside the span at distance a",
                        "deflection reported under the load",
                        "linear elastic, small deflection"],
    },
    "hydrostatic_wall": {
        "discipline": "civil",
        "fn": hydrostatic_wall,
        "params": {"rho": RHO, "b": LEN, "h": LEN},
        "example_units": {"rho": "kg/m^3", "b": "m", "h": "m"},
        "outputs": {"F_total": FORCE, "y_cp": LEN, "M_base": MOMENT},
        "formulas": ["F=rho g b h^2/2", "y_cp=2h/3 below the surface",
                     "M_base=rho g b h^3/6"],
        "assumptions": ["vertical rectangular wall",
                        "fluid at rest on one side",
                        "atmospheric pressure on both faces"],
    },
    "orifice_flow": {
        "discipline": "mechanical",
        "fn": orifice_flow,
        "params": {"Cd": DIMLESS, "D": LEN, "H": LEN},
        "example_units": {"Cd": "", "D": "m", "H": "m"},
        "outputs": {"A": AREA, "v_ideal": VEL, "Q": FLOW, "v_jet": VEL},
        "formulas": ["A=pi D^2/4", "v_ideal=sqrt(2 g H)",
                     "Q=Cd A sqrt(2 g H)"],
        "assumptions": ["sharp-edged circular orifice",
                        "constant head above the orifice centre",
                        "incompressible fluid"],
    },
    "feeder_losses": {
        "discipline": "electrical",
        "fn": feeder_losses,
        "params": {"I": AMP, "L": LEN, "R_p": RES_PER_LEN, "V_LL": VOLT,
                   "pf": DIMLESS},
        "example_units": {"I": "A", "L": "m", "R_p": "ohm/km",
                          "V_LL": "V", "pf": ""},
        "outputs": {"P_loss": POWER, "P_delivered": POWER,
                    "loss_frac": DIMLESS},
        "formulas": ["P_loss=3 I^2 R_p L",
                     "P_delivered=sqrt(3) V_LL I pf",
                     "loss_frac=P_loss/P_delivered"],
        "assumptions": ["balanced three phase", "resistive losses only",
                        "R_p per phase per length"],
    },
    "npv_euac": {
        "discipline": "mechanical",
        "fn": npv_euac,
        "params": {"C0": DIMLESS, "A": DIMLESS, "S": DIMLESS,
                   "r": DIMLESS, "n": DIMLESS},
        "example_units": {"C0": "", "A": "", "S": "", "r": "", "n": ""},
        "outputs": {"pv_factor": DIMLESS, "crf": DIMLESS,
                    "npv_cost": DIMLESS, "euac": DIMLESS},
        "formulas": ["PVF=(1-(1+r)^-n)/r", "CRF=r(1+r)^n/((1+r)^n-1)",
                     "NPV=C0+A*PVF-S*(1+r)^-n", "EUAC=NPV*CRF"],
        "assumptions": ["end-of-year cash flows",
                        "constant annual cost A over n years",
                        "constant discount rate r (decimal, 0 <= r < 1)"],
    },
    "rankine_earth_pressure": {
        "discipline": "civil",
        "fn": rankine_earth_pressure,
        "params": {"gamma": UNIT_WT, "H": LEN, "phi_deg": DIMLESS},
        "example_units": {"gamma": "kN/m^3", "H": "m", "phi_deg": ""},
        "outputs": {"K_a": DIMLESS, "K_p": DIMLESS,
                    "P_a": FORCE_PER_LEN, "P_p": FORCE_PER_LEN,
                    "y_bar": LEN, "M_base_active": MOMENT_PER_LEN},
        "formulas": ["K_a=tan^2(45-phi/2)", "K_p=tan^2(45+phi/2)",
                     "P=0.5*K*gamma*H^2", "y_bar=H/3", "M_base=P_a*H/3"],
        "assumptions": ["cohesionless dry backfill",
                        "vertical smooth wall, horizontal ground",
                        "forces and moments per unit wall length"],
    },
    "weir_discharge": {
        "discipline": "civil",
        "fn": weir_discharge,
        "params": {"C_w": DIMLESS, "L": LEN, "H": LEN},
        "example_units": {"C_w": "", "L": "m", "H": "m"},
        "outputs": {"Q": FLOW, "q_unit": (2, 0, -1, 0), "H_crit_broad": LEN},
        "formulas": ["Q=C_w*L*H^(3/2)", "q=Q/L", "y_c=(2/3)*H"],
        "assumptions": ["free unsubmerged rectangular weir flow",
                        "C_w in SI (m^0.5/s), e.g. ~1.70 broad-crested, ~1.84 sharp-crested"],
    },
    "fds_mesh_ratio": {
        "discipline": "mechanical",
        "fn": fds_mesh_ratio,
        "params": {"Q_kW": DIMLESS, "dx": LEN, "rho": RHO,
                   "cp": DIMLESS, "T_inf": DIMLESS},
        "example_units": {"Q_kW": "", "dx": "m", "rho": "kg/m^3",
                          "cp": "", "T_inf": ""},
        "outputs": {"D_star": LEN, "ratio": DIMLESS},
        "formulas": ["D*=(Q/(rho*c_p*T_inf*sqrt(g)))^(2/5)", "ratio=D*/dx"],
        "assumptions": ["Q_kW in kW, cp in J/(kg*K) (~1005 for air), T_inf in K (~293.15 ambient)",
                        "coarse ~4, moderate ~10, fine ~16 per NUREG-1824"],
    },
    "terzaghi_bearing": {
        "discipline": "civil",
        "fn": terzaghi_bearing,
        "params": {"c": STRESS, "q_sur": STRESS, "gamma": UNIT_WT,
                   "B": LEN, "phi_deg": DIMLESS, "q_applied": STRESS},
        "example_units": {"c": "kPa", "q_sur": "kPa", "gamma": "kN/m^3",
                          "B": "m", "phi_deg": "deg", "q_applied": "kPa"},
        "outputs": {"N_c": DIMLESS, "N_q": DIMLESS, "N_gamma": DIMLESS,
                    "q_ult": STRESS, "q_net": STRESS, "FS": DIMLESS},
        "formulas": ["Nq=e^(pi*tan(phi))*tan^2(45+phi/2)", "Nc=(Nq-1)/tan(phi)",
                     "N_gamma=2*(Nq+1)*tan(phi)",
                     "q_ult=c*Nc+q*Nq+0.5*gamma*B*N_gamma", "FS=q_ult/q_applied"],
        "assumptions": ["strip footing, general shear failure (Prandtl/Reissner Nc/Nq, Vesic N_gamma; Nc(0)=pi+2)",
                        "phi_deg in [0, 45); cohesionless or cohesive-frictional soil",
                        "note: classical Terzaghi factors differ slightly (e.g., Nc(0)=5.7 vs Prandtl 5.14)",
                        "per unit footing length"],
    },
    "consolidation_settlement": {
        "discipline": "civil",
        "fn": consolidation_settlement,
        "params": {"Cc": DIMLESS, "e0": DIMLESS, "H": LEN,
                   "sigma0": STRESS, "d_sigma": STRESS},
        "example_units": {"Cc": "", "e0": "", "H": "m", "sigma0": "kPa",
                          "d_sigma": "kPa"},
        "outputs": {"S": LEN, "strain": DIMLESS},
        "formulas": ["S=Cc*H/(1+e0)*log10((sigma0+d_sigma)/sigma0)",
                     "strain=S/H"],
        "assumptions": ["normally consolidated clay, 1D primary consolidation",
                        "void ratio e0 under the initial effective stress",
                        "sigma0 and d_sigma are effective stresses"],
    },
    "diaphragm_force": {
        "discipline": "structural",
        "fn": diaphragm_force,
        "params": {"wpx": FORCE, "SDS": DIMLESS, "Ie": DIMLESS,
                   "C_sd": DIMLESS},
        "example_units": {"wpx": "kN", "SDS": "", "Ie": "", "C_sd": ""},
        "outputs": {"Fpx": FORCE, "Cp": DIMLESS, "Cp_min": DIMLESS,
                    "Cp_max": DIMLESS},
        "formulas": ["Fpx=C_sd*wpx", "0.2*SDS*Ie <= Fpx/wpx <= 0.4*SDS*Ie"],
        "assumptions": ["ASCE 7 §12.10.1.1 diaphragm design force envelope",
                        "SDS and C_sd are in g units (dimensionless)",
                        "wpx is the diaphragm level seismic weight"],
    },
    "cable_ampacity": {
        "discipline": "electrical",
        "fn": cable_ampacity,
        "params": {"I_load": AMP, "I_base": AMP, "f_cont": DIMLESS,
                   "f_temp": DIMLESS, "f_adj": DIMLESS},
        "example_units": {"I_load": "A", "I_base": "A", "f_cont": "",
                          "f_temp": "", "f_adj": ""},
        "outputs": {"required": AMP, "available": AMP, "margin": AMP,
                    "utilization": DIMLESS},
        "formulas": ["required=f_cont*I_load", "available=I_base*f_temp*f_adj",
                     "margin=available-required", "utilization=required/available"],
        "assumptions": ["conservative: stacks f_cont on top of derating. NEC"
                        " 215.2(A)(1) checks them separately: f_cont*I_load"
                        " <= I_base (f_temp=f_adj=1) AND I_load <= derated"
                        " (f_cont=1). Use the task's own basis and factor",
                        "f_temp is the ambient temperature correction factor",
                        "f_adj is the conduit/bundling adjustment factor",
                        "margin >= 0 means the conductor is adequate"],
    },
    "short_circuit_current": {
        "discipline": "electrical",
        "fn": short_circuit_current,
        "params": {"V_LL": VOLT, "Z": RES, "xr": DIMLESS},
        "example_units": {"V_LL": "V", "Z": "ohm", "xr": ""},
        "outputs": {"I_sc": AMP, "I_peak": AMP},
        "formulas": ["I_sc=V_LL/(sqrt(3)*Z)",
                     "I_peak=sqrt(2)*I_sc*(1+exp(-pi/(X/R)))"],
        "assumptions": ["balanced three-phase bolted fault at the point of supply",
                        "Z is the positive-sequence source impedance magnitude",
                        "I_peak is the first-cycle peak with DC-offset decay",
                        "utility/transformer source only: add motor, generator"
                        " and inverter contributions the task includes"],
    },
    "detention_storage": {
        "discipline": "civil",
        "fn": detention_storage,
        "params": {"Q_in": FLOW, "Q_out": FLOW, "t_duration": TIME},
        "example_units": {"Q_in": "m^3/s", "Q_out": "m^3/s", "t_duration": "s"},
        "outputs": {
            "V_in": VOLUME,
            "V_out": VOLUME,
            "S_required": VOLUME,
            "peak_reduction": DIMLESS,
        },
        "formulas": [
            "V_in=Q_in*t_duration",
            "V_out=Q_out*t_duration",
            "S_required=max(0, V_in-V_out)",
            "peak_reduction=max(0, 1-Q_out/Q_in)",
        ],
        "assumptions": [
            "Modified Rational constant-duration hydrograph comparison",
            "Q_out is constant allowable release rate; S_required=0 when Q_out>=Q_in",
        ],
    },
    "pv_backfeed": {
        "discipline": "electrical",
        "fn": pv_backfeed,
        "params": {
            "P_pv": POWER,
            "V_LL": VOLT,
            "I_bus_rating": AMP,
            "I_main_breaker": AMP,
            "f_cont": DIMLESS,
        },
        "example_units": {
            "P_pv": "kW",
            "V_LL": "V",
            "I_bus_rating": "A",
            "I_main_breaker": "A",
            "f_cont": "",
        },
        "outputs": {
            "I_inv": AMP,
            "I_pv_ocpd": AMP,
            "allowable_pv_ocpd": AMP,
            "bus_margin": AMP,
            "bus_utilization": DIMLESS,
        },
        "formulas": [
            "I_inv=P_pv/(sqrt(3)*V_LL)",
            "I_pv_ocpd=f_cont*I_inv",
            "allowable_pv_ocpd=1.20*I_bus_rating-I_main_breaker",
            "bus_margin=allowable_pv_ocpd-I_pv_ocpd",
        ],
        "assumptions": [
            "balanced three-phase inverter output at unity power factor",
            "NEC 705.12(B)(3)(2) 120% busbar rule; opposite-end feed",
            "bus_margin >= 0 and bus_utilization <= 1.0 indicate compliance",
        ],
    },
    "trapezoidal_spillway": {
        "discipline": "civil",
        "fn": trapezoidal_spillway,
        "params": {"C_w": DIMLESS, "L": LEN, "z": DIMLESS, "H": LEN},
        "example_units": {"C_w": "", "L": "m", "z": "", "H": "m"},
        "outputs": {
            "Q_rect": FLOW,
            "Q_sides": FLOW,
            "Q_total": FLOW,
            "A_flow": AREA,
            "v_avg": VEL,
        },
        "formulas": [
            "Q_rect=C_w*L*H^(3/2)",
            "Q_sides=0.8*C_w*z*H^(5/2)",
            "Q_total=Q_rect+Q_sides",
            "A_flow=(L+z*H)*H",
        ],
        "assumptions": [
            "sharp-crested free unsubmerged trapezoidal weir with side slope zH:1V (z=0 for rectangular)",
            "for contracted Cipolletti weirs (z=0.25), end-contraction compensation uses Q = C_w*L*H^(3/2)",
            "C_w = (2/3)*Cd*sqrt(2g) in SI (m^0.5/s), matching weir_discharge (~1.84 sharp-crested)",
        ],
    },
}

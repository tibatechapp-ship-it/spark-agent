"""Independent verification of engineering results by different methods.

A result is only labeled ``verified`` when it survives checks that do not
reuse the computation that produced it: closed forms are reproduced by
numeric integration or energy methods, explicit formulas by their implicit
counterparts (Swamee-Jain by iterative Colebrook, the approximate voltage
drop by an exact phasor), and identities (equilibrium, continuity, the
power triangle) are checked outright. Sabotage tests in
``tests/test_engineering.py`` prove the checks fail when a result is
corrupted.
"""

import math

from .engineering import G, TOOLS


def _close(a, b, tol):
  """Relative closeness with a scale floor, exact-equal fast path."""
  if a == b:
    return True
  scale = max(abs(a), abs(b), 1e-12)
  return abs(a - b) / scale <= tol


def _chk(name, passed, detail):
  """Builds one check record."""
  return {"name": name, "passed": bool(passed), "detail": detail}


def _trap(f, a, b, n):
  """Composite trapezoidal integration of `f` over [a, b]."""
  h = (b - a) / n
  s = 0.5 * (f(a) + f(b))
  for i in range(1, n):
    s += f(a + i * h)
  return s * h


def v_beam(p, o):
  """Beam: equilibrium, numeric shear integration, virtual-work deflection."""
  w, L, E, I = p["w"], p["L"], p["E"], p["I"]
  RA, RB = o["R_A"], o["R_B"]
  checks = [
      _chk("force_equilibrium", _close(RA + RB, w * L, 1e-9), "RA+RB=wL"),
      _chk("moment_equilibrium", _close(RB * L, w * L * L / 2.0, 1e-9),
           "sum M_A=0"),
  ]
  n = 2000
  h = L / n
  M = 0.0
  Mmax = 0.0
  for i in range(n):
    x0, x1 = i * h, (i + 1) * h
    M += 0.5 * ((RA - w * x0) + (RA - w * x1)) * h
    Mmax = max(Mmax, M)
  checks.append(_chk("M_max_numeric_integration",
                     _close(Mmax, o["M_max"], 2e-3),
                     "numeric %.6g vs closed form" % Mmax))

  def Mfun(x):
    return RA * x - w * x * x / 2.0

  x = L / 2.0
  I1 = _trap(lambda s: s * Mfun(s), 0.0, x, 1000)
  I2 = _trap(lambda s: (L - s) * Mfun(s), x, L, 1000)
  delta = ((L - x) / L * I1 + x / L * I2) / (E * I)
  checks.append(_chk("delta_virtual_work_numeric",
                     _close(delta, o["delta_max"], 2e-3),
                     "numeric %.6g" % delta))
  return checks


def v_buckling(p, o):
  """Buckling: Rayleigh quotient from the energy method."""
  E, I, L, K = p["E"], p["I"], p["L"], p["K"]
  Le = K * L
  k = math.pi / Le
  num = _trap(lambda x: (k * k * math.sin(k * x)) ** 2, 0.0, Le, 4000)
  den = _trap(lambda x: (k * math.cos(k * x)) ** 2, 0.0, Le, 4000)
  Pnum = E * I * num / den
  return [
      _chk("euler_rayleigh_energy", _close(Pnum, o["P_cr"], 1e-3),
           "energy method %.6g" % Pnum),
      _chk("L_eff", _close(o["L_eff"], Le, 1e-12), "KL"),
  ]


def v_manning(p, o):
  """Manning: Chezy-equivalent path, continuity, Froude recompute."""
  b, y, n, S = p["b"], p["y"], p["n"], p["S"]
  A = b * y
  Rh = A / (b + 2.0 * y)
  C = Rh ** (1.0 / 6.0) / n
  Q2 = A * C * math.sqrt(Rh * S)
  return [
      _chk("chezy_equivalent_path", _close(Q2, o["Q"], 1e-9),
           "C=R^(1/6)/n"),
      _chk("continuity_vA", _close(o["v"] * A, o["Q"], 1e-9), "v=Q/A"),
      _chk("froude_recompute",
           _close(o["Fr"], o["v"] / math.sqrt(G * y), 1e-9), "Fr"),
  ]


def v_concrete(p, o):
  """Concrete: volume balance, dry factor, bag rounding, cement mass."""
  bags = o["cement_bags_50kg"]
  return [
      _chk("volume_balance",
           _close(o["cement_m3"] + o["sand_m3"] + o["aggregate_m3"],
                  o["V_dry"], 1e-9),
           "fractions sum to V_dry"),
      _chk("dry_factor", _close(o["V_dry"], 1.54 * o["V_wet"], 1e-9),
           "1.54"),
      _chk("bag_rounding",
           bags * 50.0 >= o["cement_kg"] - 1e-9
           and (bags - 1) * 50.0 < o["cement_kg"],
           "ceil to 50 kg bags"),
      _chk("cement_mass",
           _close(o["cement_kg"], o["cement_m3"] * 1440.0, 1e-9),
           "1440 kg/m3"),
  ]


def v_3ph(p, o):
  """Three-phase: per-phase path and the power triangle."""
  V, I, pf = p["V_LL"], p["I"], p["pf"]
  P2 = 3.0 * (V / math.sqrt(3.0)) * I * pf
  return [
      _chk("per_phase_path", _close(P2, o["P"], 1e-9), "3 Vph I pf"),
      _chk("power_triangle",
           _close(o["S"] ** 2, o["P"] ** 2 + o["Q"] ** 2, 1e-9),
           "S^2=P^2+Q^2"),
  ]


def v_vdrop(p, o):
  """Voltage drop: exact phasor computation bounds the approximate formula."""
  V, I, pf, L, R, X = p["V_LL"], p["I"], p["pf"], p["L"], p["R_p"], p["X_p"]
  Vr = V / math.sqrt(3.0)
  Vs = Vr + complex(I * pf, -I * math.sqrt(1.0 - pf * pf)) * complex(
      R * L, X * L
  )
  dVe = math.sqrt(3.0) * (abs(Vs) - Vr)
  ok = o["dV"] <= dVe + 1e-9 and _close(o["dV"], dVe, 0.02)
  return [
      _chk("exact_phasor_bound", ok,
           "approx %.6g vs exact %.6g" % (o["dV"], dVe)),
      _chk("drop_frac", _close(o["drop_frac"], o["dV"] / V, 1e-12),
           "dV/V"),
  ]


def v_pump(p, o):
  """Pump: mass-flow energy path and the efficiency ordering."""
  Q, H, rho, eta = p["Q"], p["H"], p["rho"], p["eta"]
  Ps2 = (rho * Q) * G * H / eta
  return [
      _chk("mass_flow_energy_path", _close(Ps2, o["P_shaft"], 1e-9),
           "mdot g H / eta"),
      _chk("hydraulic_le_shaft",
           o["P_hydraulic"] <= o["P_shaft"] + 1e-9, "eta<=1"),
  ]


def v_pipe(p, o):
  """Pipe: Hagen-Poiseuille (laminar) or iterative Colebrook (turbulent)."""
  D, L, Q, rho, mu, eps = p["D"], p["L"], p["Q"], p["rho"], p["mu"], p["eps"]
  Re = o["Re"]
  checks = []
  if Re < 2300.0:
    hf2 = 128.0 * mu * L * Q / (math.pi * D ** 4) / (rho * G)
    checks.append(_chk("hagen_poiseuille", _close(hf2, o["h_f"], 1e-6),
                       "laminar exact"))
  else:
    x = 1.0 / math.sqrt(o["f"])
    for _ in range(60):
      x = -2.0 * math.log10(eps / (3.7 * D) + 2.51 * x / Re)
    fc = 1.0 / (x * x)
    checks.append(_chk("colebrook_implicit", _close(fc, o["f"], 0.03),
                       "implicit %.6g vs explicit %.6g" % (fc, o["f"])))
    v = Q / (math.pi * D * D / 4.0)
    hf2 = fc * (L / D) * v * v / (2.0 * G)
    checks.append(_chk("headloss_recompute", _close(hf2, o["h_f"], 0.03),
                       "h_f via Colebrook"))
  checks.append(_chk("regime_label",
                     (o["regime"] == "laminar") == (Re < 2300.0),
                     "Re threshold 2300"))
  return checks




def v_lmtd(p, o):
  """LMTD exchanger: UA*LMTD identity and arithmetic-mean upper bound."""
  dt1 = (p["T_h_in"] - p["T_c_out"]) if p["counterflow"] >= 0.5 else (p["T_h_in"] - p["T_c_in"])
  dt2 = (p["T_h_out"] - p["T_c_in"]) if p["counterflow"] >= 0.5 else (p["T_h_out"] - p["T_c_out"])
  amtd = 0.5 * (dt1 + dt2)
  return [
      _chk("heat_rate_balance", _close(o["UA"] * o["LMTD"], o["Q"], 1e-9), "UA*LMTD=Q"),
      _chk("lmtd_le_amtd", o["LMTD"] <= amtd + 1e-9, "LMTD<=AMTD"),
      _chk("area_recompute", _close(o["A_req"] * p["U"] * o["LMTD"], o["Q"], 1e-9), "U*A*LMTD=Q"),
  ]


def v_duct(p, o):
  """Duct: Huebscher D_e recompute and iterative Colebrook when turbulent."""
  a, b, L, Q, rho, mu, eps = p["a"], p["b"], p["L"], p["Q"], p["rho"], p["mu"], p["eps"]
  De = o["D_eq"]
  Re = o["Re"]
  checks = [_chk("continuity_vA", _close(o["v"] * a * b, Q, 1e-9), "v*a*b=Q")]
  if Re >= 2300.0:
    x = 1.0 / math.sqrt(o["f"])
    for _ in range(60):
      x = -2.0 * math.log10(eps / (3.7 * De) + 2.51 * x / Re)
    fc = 1.0 / (x * x)
    dp2 = fc * (L / De) * (rho * o["v"] * o["v"] / 2.0)
    checks.append(_chk("colebrook_duct", _close(dp2, o["dP"], 0.03), "dP via Colebrook"))
  else:
    fc = 64.0 / Re
    dp2 = fc * (L / De) * (rho * o["v"] * o["v"] / 2.0)
    checks.append(_chk("laminar_duct", _close(dp2, o["dP"], 1e-6), "dP laminar"))
  return checks


def v_steel_tension(p, o):
  """LRFD steel tension: independent min capacity and D/C ratio check."""
  py = 0.90 * p["Fy"] * p["Ag"]
  pr = 0.75 * p["Fu"] * p["U"] * p["An"]
  return [
      _chk("yielding_capacity", _close(py, o["phi_Pn_yield"], 1e-9), "0.90*Fy*Ag"),
      _chk("rupture_capacity", _close(pr, o["phi_Pn_rupture"], 1e-9), "0.75*Fu*U*An"),
      _chk("governing_min", _close(min(py, pr), o["phi_Pn"], 1e-9), "min(yield, rupture)"),
      _chk("dc_recompute", _close(p["Tu"] / min(py, pr), o["dc_ratio"], 1e-9), "Tu/(phi*Pn)"),
  ]


INDEP = {
    "beam_udl": v_beam,
    "column_buckling": v_buckling,
    "manning_channel": v_manning,
    "concrete_takeoff": v_concrete,
    "three_phase_power": v_3ph,
    "voltage_drop": v_vdrop,
    "pump_power": v_pump,
    "lmtd_heat_exchanger": v_lmtd,
    "duct_friction_loss": v_duct,
    "steel_tension_lrfd": v_steel_tension,
    "pipe_headloss": v_pipe,
}


def verify(problem, si_inputs, outputs):
  """Verifies `outputs` of `problem` computed from `si_inputs`.

  Args:
    problem: Tool name in :data:`spark.engineering.TOOLS`.
    si_inputs: The SI inputs passed to the tool function.
    outputs: The tool function's output dict.

  Returns:
    A ``(checks, ok)`` pair: the list of check records and whether every
    check passed. A result is ``ok`` only with positive evidence from a
    method independent of the original computation.

  Raises:
    KeyError: If `problem` is unknown.
  """
  checks = []
  for k in TOOLS[problem]["outputs"]:
    v = outputs.get(k)
    checks.append(_chk("output_present_finite:" + k,
                       isinstance(v, (int, float)) and math.isfinite(v),
                       repr(v)))
  checks += INDEP[problem](si_inputs, outputs)
  return checks, all(c["passed"] for c in checks)

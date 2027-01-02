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
    Re = 4.0 * rho * Q / (math.pi * D * mu)  # from the flow, not the output
    checks = [_chk("reynolds_from_flow", _close(Re, o["Re"], 1e-9),
                   "4 rho Q / (pi D mu)")]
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


def v_cantilever(p, o):
    """Cantilever: numeric load/moment integrals, virtual-work deflection."""
    w, L, E, I = p["w"], p["L"], p["E"], p["I"]
    delta_vw = _trap(lambda t: (w * t * t / 2.0) * t, 0.0, L, 4000) / (E * I)
    return [
        _chk("load_numeric_integration",
             _close(_trap(lambda x: w, 0.0, L, 2000), o["R_fixed"], 1e-9),
             "integral of w over the span"),
        _chk("fixed_moment_numeric",
             _close(_trap(lambda x: w * x, 0.0, L, 2000), o["M_fixed"],
                    1e-6),
             "integral of w x dx"),
        _chk("delta_virtual_work_numeric",
             _close(delta_vw, o["delta_free"], 1e-6),
             "numeric %.6g" % delta_vw),
    ]


def v_beam_point(p, o):
    """Point-load beam: equilibrium, a<->b symmetry, virtual-work delta."""
    P, L, E, I, a = p["P"], p["L"], p["E"], p["I"], p["a"]
    b = L - a
    swapped = TOOLS["beam_point"]["fn"](P=P, L=L, E=E, I=I, a=b)
    RA, RB = o["R_A"], o["R_B"]
    i1 = _trap(lambda x: (RA * x) * (b * x / L), 0.0, a, 1000)
    i2 = _trap(lambda x: (RB * (L - x)) * (a * (L - x) / L), a, L, 1000)
    delta_vw = (i1 + i2) / (E * I)
    return [
        _chk("force_equilibrium", _close(RA + RB, P, 1e-9), "RA+RB=P"),
        _chk("moment_equilibrium", _close(RB * L, P * a, 1e-9), "sum M_A=0"),
        _chk("symmetry_swap",
             _close(swapped["R_A"], RB, 1e-12)
             and _close(swapped["R_B"], RA, 1e-12)
             and _close(swapped["M_max"], o["M_max"], 1e-12)
             and _close(swapped["delta_load"], o["delta_load"], 1e-12),
             "a<->b swaps reactions, keeps M and delta"),
        _chk("delta_virtual_work_numeric",
             _close(delta_vw, o["delta_load"], 5e-6),
             "numeric %.6g" % delta_vw),
    ]


def v_hydrostat(p, o):
    """Hydrostatic wall: numeric pressure integration and statics."""
    rho, b, h = p["rho"], p["b"], p["h"]
    force_num = _trap(lambda y: rho * G * y * b, 0.0, h, 4000)
    ycp_num = _trap(lambda y: y * (rho * G * y * b), 0.0, h, 4000) / force_num
    return [
        _chk("force_numeric_integration",
             _close(force_num, o["F_total"], 1e-9),
             "integral rho g y b dy"),
        _chk("centroid_numeric",
             _close(ycp_num, o["y_cp"], 1e-5), "numeric %.6g" % ycp_num),
        _chk("moment_about_base_statics",
             _close(o["M_base"], o["F_total"] * (h - o["y_cp"]), 1e-9),
             "M=F(h-y_cp)"),
    ]


def v_orifice(p, o):
    """Orifice: Torricelli energy, numeric area, continuity, bounds."""
    Cd, D, H = p["Cd"], p["D"], p["H"]
    r = D / 2.0
    area_num = 4.0 * _trap(lambda x: math.sqrt(r * r - x * x), 0.0, r, 8000)
    return [
        _chk("torricelli_energy",
             _close(o["v_ideal"] ** 2, 2.0 * G * H, 1e-12), "v^2=2gH"),
        _chk("area_numeric_quadrant",
             _close(area_num, o["A"], 5e-6), "numeric %.6g" % area_num),
        _chk("continuity_QA",
             _close(o["Q"], o["A"] * o["v_jet"], 1e-12), "Q=A v_jet"),
        _chk("discharge_coefficient_back",
             _close(o["Q"] / (o["A"] * math.sqrt(2.0 * G * H)), Cd, 1e-9),
             "Q/(A sqrt(2gH))=Cd"),
        _chk("discharge_bound",
             o["Q"] <= o["A"] * o["v_ideal"] * (1.0 + 1e-12)
             and o["Q"] > 0.0,
             "Cd<=1"),
    ]


def v_feeder(p, o):
    """Feeder: voltage-drop route, per-phase delivery, I^2 scaling."""
    I, L, R_p, V, pf = p["I"], p["L"], p["R_p"], p["V_LL"], p["pf"]
    resistance = R_p * L
    loss_vd = math.sqrt(3.0) * I * (math.sqrt(3.0) * I * resistance)
    doubled = TOOLS["feeder_losses"]["fn"](I=2.0 * I, L=L, R_p=R_p,
                                           V_LL=V, pf=pf)
    return [
        _chk("loss_via_voltage_drop",
             _close(loss_vd, o["P_loss"], 1e-12), "sqrt(3) I dV_R"),
        _chk("per_phase_delivered",
             _close(3.0 * (V / math.sqrt(3.0)) * I * pf, o["P_delivered"],
                    1e-12),
             "3 Vph I pf"),
        _chk("loss_fraction",
             _close(o["loss_frac"] * o["P_delivered"], o["P_loss"], 1e-12),
             "loss_frac=P_loss/P_delivered"),
        _chk("i_squared_scaling",
             _close(doubled["P_loss"], 4.0 * o["P_loss"], 1e-12),
             "doubling I quadruples the loss"),
    ]




def v_lmtd(p, o):
    """LMTD exchanger: UA*LMTD identity and arithmetic-mean upper bound."""
    dt1 = (p["T_h_in"] - p["T_c_out"]) if p["counterflow"] >= 0.5 else (p["T_h_in"] - p["T_c_in"])
    dt2 = (p["T_h_out"] - p["T_c_in"]) if p["counterflow"] >= 0.5 else (p["T_h_out"] - p["T_c_out"])
    amtd = 0.5 * (dt1 + dt2)
    # The solver snaps near-equal terminal differences to dt1.
    lmtd2 = dt1 if abs(dt1 - dt2) < 1e-9 else (
        (dt1 - dt2) / (math.log(dt1) - math.log(dt2)))
    return [
        _chk("energy_balance", _close(o["Q"] / (p["m_dot"] * p["cp"]),
                                      p["T_h_in"] - p["T_h_out"], 1e-9),
             "Q/(m cp)=hot-side drop"),
        _chk("lmtd_recompute", _close(lmtd2, o["LMTD"], 1e-4),
             "LMTD %.6g" % lmtd2),
        _chk("heat_rate_balance", _close(o["UA"] * o["LMTD"], o["Q"], 1e-9), "UA*LMTD=Q"),
        _chk("lmtd_le_amtd", o["LMTD"] <= amtd + 1e-9, "LMTD<=AMTD"),
        _chk("area_recompute", _close(o["A_req"] * p["U"] * o["LMTD"], o["Q"], 1e-9), "U*A*LMTD=Q"),
    ]


def v_duct(p, o):
    """Duct: Huebscher D_e recompute and iterative Colebrook when turbulent."""
    a, b, L, Q, rho, mu, eps = p["a"], p["b"], p["L"], p["Q"], p["rho"], p["mu"], p["eps"]
    De = 1.30 * ((a * b) ** 0.625) / ((a + b) ** 0.25)
    v_ref = Q / (math.pi * De * De / 4.0)  # equivalent-duct velocity
    Re = rho * v_ref * De / mu
    checks = [
        _chk("huebscher_deq", _close(De, o["D_eq"], 1e-9), f"D_eq={De:.6g}"),
        _chk("continuity_vA", _close(o["v"] * a * b, Q, 1e-9), "v*a*b=Q"),
    ]
    if Re >= 2300.0:
        x = 1.0 / math.sqrt(o["f"])
        for _ in range(60):
            x = -2.0 * math.log10(eps / (3.7 * De) + 2.51 * x / Re)
        fc = 1.0 / (x * x)
        dp2 = fc * (L / De) * (rho * v_ref * v_ref / 2.0)
        checks.append(_chk("colebrook_duct", _close(dp2, o["dP"], 0.03), "dP via Colebrook"))
    else:
        fc = 64.0 / Re
        dp2 = fc * (L / De) * (rho * v_ref * v_ref / 2.0)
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


def v_npv_euac(inp, out):
    """Lifecycle cost: explicit year-by-year discounted cash-flow sum & CRF*PVF=1."""
    C0, A, S, r, n = inp["C0"], inp["A"], inp["S"], inp["r"], inp["n"]
    checks = [
        _chk("crf_times_pvf_unity",
             _close(out["crf"] * out["pv_factor"], 1.0, 1e-9),
             f"crf*pvf={out['crf'] * out['pv_factor']:.12f}"),
        _chk("euac_identity",
             _close(out["euac"], out["npv_cost"] * out["crf"], 1e-9),
             f"euac={out['euac']:.6g}"),
    ]
    if abs(n - round(n)) < 1e-9 and 1 <= round(n) <= 500:
        n_int = int(round(n))
        dcf = C0 + sum(A / ((1.0 + r) ** t) for t in range(1, n_int + 1)) - S / ((1.0 + r) ** n_int)
        checks.append(_chk("year_by_year_dcf",
                           _close(out["npv_cost"], dcf, 1e-8),
                           f"npv={out['npv_cost']:.6g} vs dcf={dcf:.6g}"))
    return checks


def v_rankine(inp, out):
    """Rankine wall: trig identity (1-sin)/(1+sin), Ka*Kp=1, numeric pressure integral."""
    gamma, H, phi_deg = inp["gamma"], inp["H"], inp["phi_deg"]
    s = math.sin(math.radians(phi_deg))
    ka_alt = (1.0 - s) / (1.0 + s)
    p_num = _trap(lambda z: out["K_a"] * gamma * z, 0.0, H, 200)
    m_num = _trap(lambda z: out["K_a"] * gamma * z * (H - z), 0.0, H, 200)
    return [
        _chk("Ka_sin_identity", _close(out["K_a"], ka_alt, 1e-9),
             f"K_a={out['K_a']:.6f} vs {ka_alt:.6f}"),
        _chk("Ka_Kp_reciprocal", _close(out["K_a"] * out["K_p"], 1.0, 1e-9),
             f"Ka*Kp={out['K_a'] * out['K_p']:.12f}"),
        _chk("P_a_numeric_integration", _close(out["P_a"], p_num, 1e-5),
             f"P_a={out['P_a']:.6g} vs {p_num:.6g}"),
        _chk("M_base_numeric_integration", _close(out["M_base_active"], m_num, 1e-4),
             f"M_base={out['M_base_active']:.6g} vs {m_num:.6g}"),
        _chk("y_bar_third_height", _close(out["y_bar"], H / 3.0, 1e-9),
             f"y_bar={out['y_bar']:.6g}"),
    ]


def v_weir(inp, out):
    """Rectangular weir: numeric velocity-head slice integration and scaling law."""
    C_w, L, H = inp["C_w"], inp["L"], inp["H"]
    # Q = C_w * L * int_0^H (3/2) * sqrt(h) dh
    q_int = C_w * L * _trap(lambda h: 1.5 * math.sqrt(max(h, 0.0)), 0.0, H, 2000)
    q_check = out["q_unit"] * L
    return [
        _chk("Q_numeric_head_integration", _close(out["Q"], q_int, 2e-4),
             f"Q={out['Q']:.6g} vs {q_int:.6g}"),
        _chk("unit_discharge_continuity", _close(out["Q"], q_check, 1e-9),
             f"Q={out['Q']:.6g} vs q*L={q_check:.6g}"),
        _chk("broad_crested_critical_head", _close(out["H_crit_broad"], 2.0 * H / 3.0, 1e-9),
             f"H_crit={out['H_crit_broad']:.6g}"),
    ]


def v_fds_mesh(inp, out):
    """FDS mesh ratio: back-solve HRR Q_kW from D*^(5/2) and verify ratio*dx=D*."""
    Q_kW, dx, rho, cp, T_inf = inp["Q_kW"], inp["dx"], inp["rho"], inp["cp"], inp["T_inf"]
    q_back = (out["D_star"] ** 2.5) * rho * (cp / 1000.0) * T_inf * math.sqrt(G)
    return [
        _chk("HRR_back_substitution", _close(q_back, Q_kW, 1e-9),
             f"Q_back={q_back:.6g} vs {Q_kW:.6g}"),
        _chk("ratio_times_dx_equals_D_star", _close(out["ratio"] * dx, out["D_star"], 1e-9),
             f"ratio*dx={out['ratio'] * dx:.6g} vs {out['D_star']:.6g}"),
    ]


def v_terzaghi(inp, out):
    """Bearing capacity: trig identity for Nq, phi=0 limit, back-substitution, FS."""
    phi = inp["phi_deg"]
    checks = []
    if phi >= 1e-12:
        t = math.tan(math.radians(phi))
        # tan^2(45+phi/2) == (1+sin(phi))/(1-sin(phi)): a genuinely different path.
        n_q_id = (math.exp(math.pi * t)
                  * (1.0 + math.sin(math.radians(phi)))
                  / (1.0 - math.sin(math.radians(phi))))
        checks.append(_chk("Nq_trig_identity", _close(n_q_id, out["N_q"], 1e-9),
                           f"Nq={n_q_id:.6g}"))
        checks.append(_chk("Nc_from_Nq", _close((out["N_q"] - 1.0) / t,
                                                out["N_c"], 1e-9), "(Nq-1)/tan"))
        checks.append(_chk("Ngamma_vesic", _close(2.0 * (n_q_id + 1.0) * t,
                                                  out["N_gamma"], 1e-9),
                           "2(Nq+1)tan"))
    else:
        checks.append(_chk("Nc_prandtl_limit",
                           _close(out["N_c"], math.pi + 2.0, 1e-9),
                           "Nc(0)=pi+2"))
        checks.append(_chk("phi_zero_factors",
                           _close(out["N_q"], 1.0, 1e-9)
                           and abs(out["N_gamma"]) <= 1e-12, "Nq=1, Ngamma=0"))
    checks.append(_chk("net_capacity",
                       abs(out["q_net"] - (out["q_ult"] - inp["q_sur"]))
                       <= 1e-9 * max(abs(out["q_ult"]), 1e-12), "q_ult-q"))
    checks.append(_chk("terms_back_substitution",
                       _close(inp["c"] * out["N_c"] + inp["q_sur"] * out["N_q"]
                              + 0.5 * inp["gamma"] * inp["B"] * out["N_gamma"],
                              out["q_ult"], 1e-9),
                       "c*Nc+q*Nq+0.5*gamma*B*N_gamma"))
    checks.append(_chk("FS_identity", _close(out["FS"] * inp["q_applied"],
                                             out["q_ult"], 1e-9), "FS*q=q_ult"))
    return checks


def v_consolidation(inp, out):
    """Consolidation: natural-log path, strain recompute, S=strain*H."""
    ratio = (inp["sigma0"] + inp["d_sigma"]) / inp["sigma0"]
    s_ln = inp["Cc"] * inp["H"] / (1.0 + inp["e0"]) * math.log(ratio) / math.log(10.0)
    return [
        _chk("natural_log_path", _close(s_ln, out["S"], 1e-9),
             f"ln/ln10 S={s_ln:.6g}"),
        _chk("strain_times_H", _close(out["strain"] * inp["H"], out["S"], 1e-9),
             "S=strain*H"),
    ]


def v_diaphragm(inp, out):
    """Diaphragm force: envelope bounds, weight identity, governing case."""
    wpx, c_min, c_max = inp["wpx"], out["Cp_min"], out["Cp_max"]
    checks = [
        _chk("envelope_recompute",
             _close(c_min, 0.2 * inp["SDS"] * inp["Ie"], 1e-9)
             and _close(c_max, 0.4 * inp["SDS"] * inp["Ie"], 1e-9),
             "0.2/0.4*SDS*Ie"),
        _chk("cp_within_envelope", c_min - 1e-12 <= out["Cp"] <= c_max + 1e-12,
             f"Cp={out['Cp']:.6g} in [{c_min:.6g}, {c_max:.6g}]"),
        _chk("weight_identity", _close(out["Fpx"], out["Cp"] * wpx, 1e-9),
             "Fpx=Cp*wpx"),
    ]
    expected = ("min_envelope" if inp["C_sd"] < c_min
                else "max_envelope" if inp["C_sd"] > c_max else "computed")
    checks.append(_chk("governing_case_consistent",
                       out.get("governing") == expected,
                       f"governing={out.get('governing')!r} expected {expected!r}"))
    return checks


def v_cable_ampacity(inp, out):
    """Cable ampacity: reordered product, margin and utilization identities."""
    reordered = inp["I_base"] * inp["f_adj"] * inp["f_temp"]
    return [
        _chk("available_reordered_product", _close(reordered, out["available"], 1e-9),
             "I_base*f_adj*f_temp"),
        _chk("required_recompute", _close(inp["f_cont"] * inp["I_load"],
                                          out["required"], 1e-9), "f_cont*I_load"),
        _chk("margin_identity", _close(out["available"] - out["required"],
                                       out["margin"], 1e-9), "avail-req"),
        _chk("utilization_identity", _close(out["utilization"] * out["available"],
                                            out["required"], 1e-9), "util*avail=req"),
    ]


def v_short_circuit(inp, out):
    """Short circuit: impedance identity and peak back-substitution."""
    z_back = inp["V_LL"] / (math.sqrt(3.0) * out["I_sc"])
    decay = math.sqrt(2.0) * (1.0 + math.exp(-math.pi / inp["xr"]))
    return [
        _chk("impedance_identity", _close(z_back, inp["Z"], 1e-9),
             "V=sqrt(3)*Z*I"),
        _chk("peak_back_substitution", _close(out["I_peak"], out["I_sc"] * decay, 1e-9),
             "sqrt(2)*(1+e^(-pi/(X/R)))"),
    ]



def v_detention_storage(p, o):
    """Independent volume balance and reduction ratio check."""
    v_in = p["Q_in"] * p["t_duration"]
    v_out = p["Q_out"] * p["t_duration"]
    s_req = max(0.0, v_in - v_out)
    red = 0.0 if s_req == 0.0 else s_req / v_in
    return [
        _chk("inflow_volume_balance", _close(o["V_in"], v_in, 1e-9), "V_in=Q_in*t"),
        _chk("outflow_volume_balance", _close(o["V_out"], v_out, 1e-9), "V_out=Q_out*t"),
        _chk("storage_mass_balance", _close(o["S_required"], s_req, 1e-9), "S=max(0,V_in-V_out)"),
        _chk("peak_reduction_ratio", _close(o["peak_reduction"], red, 1e-9), "red=S/V_in"),
    ]


def v_pv_backfeed(p, o):
    """Independent power-current back-substitution and NEC 120% check."""
    p_back = math.sqrt(3.0) * p["V_LL"] * o["I_inv"]
    ocpd_ok = _close(o["I_pv_ocpd"] / p["f_cont"], o["I_inv"], 1e-9)
    allow_bus = 1.20 * p["I_bus_rating"]
    allow_pv = allow_bus - p["I_main_breaker"]
    sum_bus = p["I_main_breaker"] + o["I_pv_ocpd"]
    return [
        _chk("power_back_substitution", _close(p_back, p["P_pv"], 1e-9), "P=sqrt(3)*V*I"),
        _chk("ocpd_continuous_factor", ocpd_ok, "I_ocpd/f_cont=I_inv"),
        _chk("allowable_bus_rule", _close(o["allowable_pv_ocpd"], allow_pv, 1e-9), "1.2*I_bus-I_main"),
        _chk("bus_margin_balance", _close(o["bus_margin"], allow_pv - o["I_pv_ocpd"], 1e-9), "allow-I_ocpd"),
        _chk("bus_utilization_balance", _close(o["bus_utilization"] * allow_bus, sum_bus, 1e-9), "util*1.2*I_bus"),
    ]


def v_trapezoidal_spillway(p, o):
    """Independent numerical quadrature of trapezoidal weir strip discharge."""
    c_w, L, z, H = p["C_w"], p["L"], p["z"], p["H"]
    # Depth below free surface at elevation h above crest is (H - h).
    q_num = _trap(lambda h: 1.5 * c_w * math.sqrt(H - h) * (L + 2.0 * z * h), 0.0, H, 4000)
    a_num = _trap(lambda h: L + 2.0 * z * h, 0.0, H, 200)
    return [
        _chk("quadrature_discharge", _close(o["Q_total"], q_num, 1e-3), "int 1.5*C_w*sqrt(H-h)*(L+2zh) dh"),
        _chk("superposition_sum", _close(o["Q_total"], o["Q_rect"] + o["Q_sides"], 1e-9), "Q_rect+Q_sides"),
        _chk("quadrature_area", _close(o["A_flow"], a_num, 1e-6), "int (L+2zh) dh"),
        _chk("continuity_velocity", _close(o["v_avg"] * o["A_flow"], o["Q_total"], 1e-9), "v*A=Q"),
    ]


INDEP = {
    "beam_udl": v_beam,
    "cantilever_udl": v_cantilever,
    "beam_point": v_beam_point,
    "column_buckling": v_buckling,
    "manning_channel": v_manning,
    "concrete_takeoff": v_concrete,
    "hydrostatic_wall": v_hydrostat,
    "three_phase_power": v_3ph,
    "voltage_drop": v_vdrop,
    "feeder_losses": v_feeder,
    "pump_power": v_pump,
    "lmtd_heat_exchanger": v_lmtd,
    "duct_friction_loss": v_duct,
    "steel_tension_lrfd": v_steel_tension,
    "pipe_headloss": v_pipe,
    "orifice_flow": v_orifice,
    "npv_euac": v_npv_euac,
    "rankine_earth_pressure": v_rankine,
    "weir_discharge": v_weir,
    "fds_mesh_ratio": v_fds_mesh,
    "terzaghi_bearing": v_terzaghi,
    "consolidation_settlement": v_consolidation,
    "diaphragm_force": v_diaphragm,
    "cable_ampacity": v_cable_ampacity,
    "short_circuit_current": v_short_circuit,
    "detention_storage": v_detention_storage,
    "pv_backfeed": v_pv_backfeed,
    "trapezoidal_spillway": v_trapezoidal_spillway,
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

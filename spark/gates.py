"""Phase-1 verification gates from the 2027-01-01 benchmark review.

Five evidence-backed checks, each closing a defect observed in a real
head-to-head run (2027-01-01; see ``tests/test_phase1_gates.py``):

- **Standard-calculation gate** (:func:`standard_calc_gaps`) — a task that
  asks for a calculation the catalog covers (``spark.engineering.TOOLS``)
  and wants one of its outputs must show a *verified*
  ``solve_engineering`` run for that family. A raw python computation
  slipped a meter-per-millimeter unit error past a same-model verifier
  once; a verified solve cannot (its independent checks are unit-aware).
- **Verified-value cross-check** (:func:`verified_value_gaps`) — numbers a
  deliverable prints next to a solved quantity are compared, unit-aware
  via :mod:`spark.units` and filtered by dimension, against the verified
  outputs. Only a *conflicting* value fires; bare numbers (no unit), the
  limit/span neighbors, and foreign-dimension quantities never fire.
- **Red-test gate** (:func:`red_test_gaps`) — a task that demands tests
  (or whose deliverables include test modules) must leave the container
  with a green ``python3 -m unittest`` run. Shipping a 5-of-6-failing
  suite once cost the whole deliverable.
- **JSON type gate** (:func:`json_type_gaps`) — unit-suffixed keys in JSON
  deliverables (``midspan_deflection_mm``) must hold JSON numbers (and
  ``*_ok`` keys booleans), never numeric strings.
- **Final-message hygiene** (:func:`final_message_usable`) — the grader
  reads ``final_message``; a leaked tool-call JSON blob or an all-code-fence
  body is rejected so the evidence footer takes over.

Every check returns problem strings in the verifier's gap vocabulary so
they flow through dedup and the bounded fix rounds like any other gap,
and every check is tuned against false alarms: absence of evidence (no
number printed, no output asked for, no test demanded, no unit-suffixed
JSON key) is never a failure. All gates switch off together with
``SPARK_PHASE1_GATES=0``.
"""

import json
import math
import math
import os
import re
import shlex

import taskbridge

from . import disciplines, engineering, units


def advisory():
    """Whether heuristic gates inform the reviewer instead of forcing fixes.

    On by default; ``SPARK_STRICT_GATES=1`` restores the blocking behavior.
    """
    return os.environ.get("SPARK_STRICT_GATES", "0") in ("", "0", "false", "no")


def _enabled():
    """Whether the phase-1 gates run (default on; ``SPARK_PHASE1_GATES=0`` off)."""
    return os.environ.get("SPARK_PHASE1_GATES", "1") not in ("", "0", "false", "no")


def _norm_text(text):
    """Lowercases and normalizes Arabic diacritics, tatweel, and hamza forms."""
    return disciplines._normalize_text(text or "")


# ---------------------------------------------------------------------------
# Gate 1: standard-calculation gate
# ---------------------------------------------------------------------------
# Solver family -> (fire signals, required-output signals). A family
# fires only when a fire signal names the calculation AND the instruction actually asks for one of the
# family's outputs — asking for the service *current* is not a demand for
# three_phase_power's power outputs, so sizing tasks never false-fire.
# Signals are lowercase whole words over diacritic-stripped text; Arabic
# spellings fold hamza forms via the norm text. Deliberately narrow: only
# phrases that name the calculation itself or its headline output.
_FAMILY_SIGNALS = (
    ("beam_udl", ("simply supported", "uniformly distributed",
                  "محمل بسيط", "الحمل الموزع"),
     ("reaction", "bending moment", "midspan", "mid-span", "deflection", "ترخيم",
      "عزم", "رد الفعل")),
    ("cantilever_udl", ("cantilever beam", "كمرة كابولية", "كابولي"), ("deflection", "moment", "ترخيم", "عزم")),
    ("beam_point", ("point load", "concentrated load"),
     ("deflection", "moment", "reaction")),
    ("column_buckling", ("buckling", "euler load", "critical load"),
     ("critical load", "critical buckling load", "euler load", "buckling load",
      "buckling capacity", "buckling strength", "p_cr", "pcr")),
    ("steel_tension_lrfd", ("lrfd", "tension member"),
     ("tensile strength", "tension capacity", "tensile capacity", "tension strength",
      "design strength", "design capacity", "design tensile", "phi_pn", "φpn")),
    ("hydrostatic_wall", ("hydrostatic force", "hydrostatic pressure", "hydrostatic load",
                         "hydrostatic loading", "retaining wall"),
     ("force", "thrust", "resultant", "moment", "center of pressure",
      "centre of pressure")),
    ("manning_channel", ("manning", "open channel"), ("flow", "discharge")),
    ("concrete_takeoff", ("concrete takeoff", "concrete quantity",
                          "concrete quantities", "كمية الخرسانة"),
     ("volume", "quantity", "quantities", "cement", "m3", "m³", "cubic", "كمية", "حجم")),
    ("rankine_earth_pressure", ("rankine", "earth pressure"),
     ("force", "thrust", "resultant", "active", "passive", "coefficient")),
    ("weir_discharge", ("weir",), ("discharge", "flow", "تصرف")),
    ("terzaghi_bearing", ("bearing capacity", "terzaghi"),
     ("ultimate", "allowable", "factor of safety", "safety factor", "q_ult", "qult")),
    ("consolidation_settlement", ("consolidation", "هبوط التماسك", "التماسك"), ("settlement", "هبوط", "ترسيب")),
    ("diaphragm_force", ("diaphragm force", "asce 7"),
     ("diaphragm force", "diaphragm design force", "fpx", "f_px")),
    ("cable_ampacity", ("ampacity", "ampacities"),
     ("required", "derated", "adjusted", "corrected", "allowable", "available",
      "amp", "amps", "ampere", "amperes")),
    ("short_circuit_current", ("short circuit", "short-circuit", "قصر الدائرة", "تيار قصر", "تيار القصر"),
     ("current", "تيار")),
    ("feeder_losses", ("feeder loss",), ("loss", "فقد")),
    ("three_phase_power", ("three-phase", "three phase"),
     ("apparent power", "active power", "reactive", "kva", "power factor",
      "design load", "قدرة")),
    ("voltage_drop", ("voltage drop", "هبوط الجهد"),
     ("percent", "percentage", "%", "volt", "volts", "v", "calculate", "compute",
      "determine", "احسب", "حساب")),
    ("pump_power", ("pump power", "pump sizing", "shaft power", "hydraulic power", "قدرة المضخة", "مضخة"),
     ("power", "قدرة")),
    ("pipe_headloss", ("head loss", "friction loss", "فقد الاحتكاك"),
     ("pipe", "piping", "pipeline", "darcy", "hazen", "انبوب", "انابيب", "مواسير")),
    ("lmtd_heat_exchanger", ("lmtd", "heat exchanger", "مبادل حراري"),
     ("lmtd", "log mean", "area", "heat duty", "duty", "heat transfer rate", "مساحة")),
    ("duct_friction_loss", ("duct friction", "duct pressure"),
     ("loss", "drop", "friction rate", "pa")),
    ("orifice_flow", ("orifice",), ("discharge", "flow", "تصرف")),
    ("npv_euac", ("npv", "euac", "lifecycle cost", "life-cycle cost", "life cycle cost", "present worth"),
     ("cost", "npv", "euac", "present worth", "net present value", "annual cost")),
    ("fds_mesh_ratio", ("fds", "mesh ratio", "grid study"),
     ("mesh ratio", "grid resolution", "mesh resolution", "cell size", "d*/dx",
      "characteristic fire diameter")),
)


_SIGNAL_RX = {}
# Arabic attaches conjunctions, prepositions, and the article to a word.
_AR_PREFIX = r"(?:[وف]?(?:[بلك]?(?:ال)?|لل))"
_AR_SUFFIX = r"(?:ات|ها|ه)?"


def _has_signal(sig, text):
    """Whether `sig` occurs in `text` as a whole word or phrase."""
    rx = _SIGNAL_RX.get(sig)
    if rx is None:
        body = re.escape(sig).replace(r"\ ", r"\s+")
        if re.search(r"[\u0600-\u06FF]", sig):
            rx = re.compile(r"(?<!\w)" + _AR_PREFIX + body + _AR_SUFFIX + r"(?!\w)")
        else:
            lead = r"(?<![a-z_])" if sig[0].isalnum() else ""
            tail = ""
            if sig[-1].isalpha():
                tail = r"(?:s|es)?(?![a-z_])"
            elif sig[-1].isdigit():
                tail = r"(?![0-9])"
            rx = re.compile(lead + body + tail)
        _SIGNAL_RX[sig] = rx
    return rx.search(text) is not None


# Hydrostatic signals count only when they act on a wall.
_HYDRO_WALL_RX = re.compile(
    r"\bhydrostatic\s+(?:water\s+)?(?:forces?|pressures?|load(?:s|ing)?)\b"
    r"[^.\n]{0,80}?\b(?:on|against|acting\s+on|behind|upon)\b[^.\n]{0,60}?"
    r"\b(?:walls?|gates?|dams?)\b"
    r"|\b(?:walls?|gates?|dams?)\b[^.\n]{0,80}?\bhydrostatic\s+(?:water\s+)?"
    r"(?:forces?|pressures?|load(?:s|ing)?)\b"
)


def standard_calc_gaps(instruction, solves):
    """Families the instruction asks for that lack a verified solve run.

    Args:
      instruction: The task instruction text.
      solves: The run state's ``solves`` list (one record per
        ``solve_engineering`` call, carrying ``problem`` and ``status``).

    Returns:
      Gap strings, one per uncovered family; empty when every family the
      instruction names (and wants outputs of) shows a verified solve, or
      when no family fires. ``SPARK_PHASE1_GATES=0`` disables the gate.
    """
    if not _enabled():
        return []
    text = _norm_text(instruction)
    if not text:
        return []
    verified = {s.get("problem") for s in (solves or [])
                if s.get("status") == "verified"}
    gaps = []
    for family, fire, want in _FAMILY_SIGNALS:
        if family in verified:
            continue
        if family == "hydrostatic_wall":
            if not (_HYDRO_WALL_RX.search(text) or _has_signal("retaining wall", text)):
                continue
        elif not any(_has_signal(sig, text) for sig in fire):
            continue
        if not any(_has_signal(sig, text) for sig in want):
            continue  # the calculation is named but its output is not asked for
        gaps.append(
            f"standard-calc: the task asks for a {family} calculation but no"
            " verified solve_engineering run for it was recorded; call"
            " solve_engineering for it (it unit-checks and independently"
            " verifies) instead of, or alongside, raw python"
        )
    return gaps


# ---------------------------------------------------------------------------
# Gate 2: verified-value cross-check
# ---------------------------------------------------------------------------
# Per solver family: the headline output keys worth cross-checking and how
# deliverable prose names them. Only headline quantities are checked —
# every extra quantity is another false-gap surface, and a fix round is
# economics, not charity.
_PROBLEM_QUANTITIES = {
    "beam_udl": ("delta_max", "M_max", "R_A", "R_B"),
    "cantilever_udl": ("delta_free", "M_fixed"),
    "beam_point": ("delta_load", "M_max"),
    "column_buckling": ("P_cr",),
    "manning_channel": ("Q",),
    "weir_discharge": ("Q",),
    "orifice_flow": ("Q",),
    "pipe_headloss": ("h_f",),
    "duct_friction_loss": ("dP",),
    "voltage_drop": ("dV",),
    "pump_power": ("P_shaft", "P_hydraulic"),
    "three_phase_power": ("P",),
    "hydrostatic_wall": ("F_total",),
    "steel_tension_lrfd": ("phi_Pn",),
    "concrete_takeoff": ("V_wet", "V_dry"),
    "feeder_losses": ("P_loss", "P_delivered"),
    "npv_euac": ("npv_cost", "euac"),
    "rankine_earth_pressure": ("P_a", "P_p"),
    "fds_mesh_ratio": ("ratio",),
    "terzaghi_bearing": ("q_ult", "q_net", "FS"),
    "consolidation_settlement": ("S",),
    "diaphragm_force": ("Fpx",),
    "cable_ampacity": ("required", "available"),
    "short_circuit_current": ("I_sc", "I_peak"),
    "lmtd_heat_exchanger": ("LMTD", "Q", "A_req"),
    "detention_storage": ("S_required",),
    "pv_backfeed": ("I_inv", "bus_margin"),
    "trapezoidal_spillway": ("Q_total",),
}

_QUANTITY_LABELS = {
    "delta_max": re.compile(r"deflection|ترخيم|انحراف|δ", re.I),
    "delta_free": re.compile(r"deflection|ترخيم|انحراف|δ", re.I),
    "delta_load": re.compile(r"deflection|ترخيم|انحراف|δ", re.I),
    "M_max": re.compile(r"(?:bending\s+)?moment|عزم الانحناء|عزم", re.I),
    "M_fixed": re.compile(r"(?:fixed|bending)\s+moment|عزم", re.I),
    "R_A": re.compile(r"reaction|رد(?:ّ)? الفعل", re.I),
    "R_B": re.compile(r"reaction|رد(?:ّ)? الفعل", re.I),
    "P_cr": re.compile(r"buckling|critical load|انبعاج|حمل الانبعاج", re.I),
    "Q": re.compile(r"flow(?: rate)?|discharge|تصرف|التصرف", re.I),
    "h_f": re.compile(r"head loss|friction loss|فقد", re.I),
    "dP": re.compile(r"pressure (?:drop|loss)|فقد الضغط", re.I),
    "dV": re.compile(r"voltage drop|هبوط", re.I),
    "P_shaft": re.compile(r"(?:shaft|motor) power|قدرة", re.I),
    "P_hydraulic": re.compile(r"(?:hydraulic|fluid) power|قدرة", re.I),
    "P": re.compile(r"(?:active|real) power|القدرة", re.I),
    "F_total": re.compile(r"(?:hydrostatic|lateral) (?:force|pressure)|القوة", re.I),
    "phi_Pn": re.compile(r"design (?:tensile )?capacity|phi_pn|φPn|المقاومة التصميمية", re.I),
    "V_wet": re.compile(r"wet volume|concrete volume|كمية الخرسانة", re.I),
    "V_dry": re.compile(r"dry volume|حجم جاف", re.I),
    "P_loss": re.compile(r"feeder loss|power loss|فقد القدرة", re.I),
    "P_delivered": re.compile(r"delivered power|القدرة الواصلة", re.I),
    "npv_cost": re.compile(r"\bnpv\b|net present value|صافي القيمة الحالية", re.I),
    "euac": re.compile(r"\beuac\b|equivalent uniform annual", re.I),
    "P_a": re.compile(r"active (?:earth )?(?:force|thrust|pressure)|ضغط التربة الفعال", re.I),
    "P_p": re.compile(r"passive (?:earth )?(?:force|thrust|pressure)", re.I),
    "ratio": re.compile(r"mesh ratio|d\*/dx", re.I),
    "q_ult": re.compile(r"ultimate bearing|قدرة التحمل القصوى", re.I),
    "q_net": re.compile(r"net (?:ultimate )?bearing|قدرة التحمل الصافية", re.I),
    "FS": re.compile(r"factor of safety|\bFS\b|معامل الأمان", re.I),
    "S": re.compile(r"consolidation settlement|settlement|هبوط التماسك", re.I),
    "Fpx": re.compile(r"diaphragm force|F_?px|قوة الغشاء", re.I),
    "required": re.compile(r"required ampacity|I_req", re.I),
    "available": re.compile(r"derated ampacity|available ampacity", re.I),
    "I_sc": re.compile(r"short[- ]circuit current|I_sc|تيار القصر", re.I),
    "I_peak": re.compile(r"peak (?:short[- ]circuit |fault )?current|I_peak", re.I),
    "LMTD": re.compile(r"\bLMTD\b|log mean temperature", re.I),
    "A_req": re.compile(r"required (?:heat transfer )?area|A_req", re.I),
    "S_required": re.compile(r"detention(?: storage)?(?: volume)?|required storage|S_required|حجم التخزين", re.I),
    "I_inv": re.compile(r"inverter (?:output )?current|I_inv|تيار العاكس", re.I),
    "bus_margin": re.compile(r"bus(?:bar)? margin|backfeed margin|bus_margin", re.I),
    "Q_total": re.compile(r"(?:total )?spillway discharge|total discharge|Q_total|التصرف الكلي", re.I),
}

def _bounded(rx):
    """Wraps a label pattern in word boundaries (plurals allowed)."""
    return re.compile(
        r"(?<![^\W\d_])" + _AR_PREFIX + "?(?:" + rx.pattern + r")"
        r"(?:s|es|ات)?(?![^\W\d_])", rx.flags)


_QUANTITY_LABELS = {k: _bounded(rx) for k, rx in _QUANTITY_LABELS.items()}

# A number with a unit written next to it: "20.6 mm", "54 kN·m", "95 %".
# Bare numbers are deliberately NOT candidates: a quantity printed without
# a unit is the content gap check's business, and capturing every nearby
# bare number (spans, factors) would manufacture contradictions.
_NUMBER_UNIT_RX = re.compile(
    r"(?<![\w.])(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:[.,]\d+)?)\s*"
    r"(m3/s|m³/s|m\^3/s|L/s|l/s|m/s|ft/s|kN·m|kN-m|kN\*m|kNm|N·m|N-m|N\*m|kN/m|MN|mN|kN|N\b"
    r"|MPa|GPa|kPa|Pa\b|mm|cm|km|m\b|in\b|ft\b|psi|ksi|kip|kips"
    r"|kWh|MWh|kW|MW|mW|GW|W\b|kVAR|kvar|kVA|kV|V\b|kA|mA|A\b|kg|t\b"
    r"|gpm|cfm|hp\b|m3|m³|m2|m²|L\b|s\b|min\b|h\b|%|deg|°C|°F)"
    # Never accept a prefix of a longer or compound unit ("kN/m2", "mm/s").
    r"(?![A-Za-z0-9²³^·⋅*]|\s?/\s?[A-Za-z(]|[-.](?:m|ft|in|s|h|hr)\b|\s+per\s)"
)
# A number that names a *different* quantity of the same dimension (the
# limit, the span, the allowable value) is the memo's neighbor, not the
# solved value: never treat it as a contradiction.
_NEIGHBOR_RX = re.compile(
    r"\b(?:limit|allowable|permitted|span|depth|width|height|thickness"
    r"|حد|المسموح|الامتداد|العمق|العرض|السماكة)\b",
    re.I,
)


def _candidates_near(text, label_rx, window=120, dim=None):
    """Collects ``(value, unit)`` tokens near label matches in `text`.

    Unit-bearing tokens only, and a token sitting next to a limit/span/
    neighbor keyword (before or after it) is dropped: "the 24 mm limit"
    names the limit, not the solved deflection. A comma is a thousands
    separator only in strict groups of three ("1,234 mm" is 1234); a
    single comma is a decimal point ("12,5 mm" is 12.5, not 125).
    With `dim`, only the nearest same-dimension value after each label
    is kept.
    """
    out = []
    for m in label_rx.finditer(text):
        lo, hi = max(0, m.start() - window), min(len(text), m.end() + window)
        if dim is not None:
            lo = m.end()
        for nm in _NUMBER_UNIT_RX.finditer(text[lo:hi]):
            before = text[max(0, lo + nm.start() - 40):lo + nm.start()]
            after = text[lo + nm.end():lo + nm.end() + 12]
            if _NEIGHBOR_RX.search(before) or _NEIGHBOR_RX.search(after):
                continue
            raw = nm.group(1)
            if re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw):
                raw = raw.replace(",", "")  # thousands grouping
            else:
                raw = raw.replace(",", ".")  # decimal comma
            try:
                val = float(raw)
            except ValueError:
                continue
            cand = (val, (nm.group(2) or "").strip())
            if dim is not None:
                if _same_dim_values([cand], dim):
                    out.append(cand)
                    break
                continue
            out.append(cand)
    return out


def _same_dim_values(cands, dim):
    """Reduces candidates to same-dimension ``(si, value, unit)`` triples.

    Args:
      cands: ``(value, unit)`` tokens near a quantity label.
      dim: The verified output's dimension tuple.

    Returns:
      Triples for candidates whose dimension matches `dim`; candidates
      with unknown units or foreign dimensions carry no evidence either
      way and are dropped, so they can never silence a real conflict.
    """
    out = []
    for v, u in cands:
        try:
            norm_u = (u.replace("m3", "m^3").replace("m2", "m^2")
                      .replace("l/s", "L/s"))
            si, got = units.to_si(v, units.clean_unit(norm_u))
        except units.UnitError:
            continue
        if units.dim_ok(got, dim):
            out.append((si, v, u))
    return out


def _close(a, b, tol=0.02):
    """Relative closeness within `tol` (3-significant-figure rounding fits)."""
    if b == 0:
        return abs(a) < 1e-12
    return abs(a - b) / abs(b) <= tol


def verified_value_gaps(deliverable_text, solves):
    """Deliverable numbers that contradict verified solve outputs.

    Args:
      deliverable_text: Concatenated text of the text-format deliverables.
      solves: The run state's ``solves`` list; only records with
        ``status == "verified"`` and numeric outputs are trusted.

    Returns:
      Gap strings, at most one per verified solve; empty when every
      printed number next to a solved quantity matches unit-adjusted, or
      when no solved quantity is printed at all.
    """
    if not _enabled():
        return []
    verified = [s for s in (solves or []) if s.get("status") == "verified"]
    if not verified or not deliverable_text:
        return []
    text = deliverable_text[:400000]
    # Group by the label the prose uses, so one printed value may agree
    # with any solve (or sibling output) sharing that label.
    groups = {}
    for idx, solve in enumerate(verified[:40]):
        problem = solve.get("problem")
        outputs = solve.get("outputs") or {}
        for key in _PROBLEM_QUANTITIES.get(problem, ()):
            value = outputs.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            spec = (engineering.TOOLS.get(problem) or {}).get("outputs") or {}
            dim = spec.get(key)
            if dim is None or not any(dim):
                continue  # unknown or dimensionless: no unit evidence
            label_rx = _QUANTITY_LABELS.get(key)
            if label_rx is None:
                continue
            group = groups.setdefault((label_rx.pattern, tuple(dim)),
                                      {"key": key, "idx": idx, "rx": label_rx,
                                       "dim": dim, "values": []})
            group["values"].append(float(value))
    gaps = []
    reported = set()
    for group in groups.values():
        if group["idx"] in reported:
            continue  # one gap per solve is enough for a fix round
        key, dim, values = group["key"], group["dim"], group["values"]
        cands = _candidates_near(text, group["rx"], dim=dim)
        if not cands:
            continue  # the deliverable never prints this quantity
        relevant = _same_dim_values(cands, dim)
        if not relevant:
            continue  # only other quantities printed: never a fire
        if any(_close(si, value) for si, _v, _u in relevant for value in values):
            continue  # a same-dimension value agrees with a solve
        _si, v, u = relevant[0]
        if advisory():
            gaps.append(
                "verified-value: the deliverables state"
                f" {v:.6g} {u or '(unitless)'} near {key}; a solver run gave"
                f" {values[0]:.6g} (SI). These may be different quantities"
                " (a total, another case, the task's own method); check"
                " before treating it as an error")
            reported.add(group["idx"])
            continue
        gaps.append(
            "verified-value: the deliverables state"
            f" {v:.6g} {u or '(unitless)'} for {key} but the verified"
            f" computation gives {values[0]:.6g} (SI); fix the value or"
            " its unit to match the verified result"
        )
        reported.add(group["idx"])
    return gaps


# ---------------------------------------------------------------------------
# Gate 3: red-test gate
# ---------------------------------------------------------------------------
_TEST_FILE_RX = re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$", re.I)
_TEST_DEMAND_RX = re.compile(
    r"\btests?\b|\bunittest\b|\bpytest\b|اختبار|اختبارات", re.I,
)


async def red_test_gaps(session, paths, instruction):
    """Tasks that demand tests must leave a green unittest run behind.

    Args:
      session: Active ``taskbridge.Session`` (exec for the test run).
      paths: Deliverable paths found on disk.
      instruction: The task instruction text.

    Returns:
      Gap strings; empty when the suite passes (or when nothing in the
      task or the deliverables asks for tests — never a false gap).
    """
    if not _enabled():
        return []
    test_files = [p for p in (paths or []) if _TEST_FILE_RX.search(p)]
    if not test_files:
        return []  # no test module delivered: missing-file checks own that
    if not (instruction and _TEST_DEMAND_RX.search(instruction)):
        return []  # tests shipped but not demanded: not this gate's business
    try:
        res = await session.exec(
            # pipefail keeps the suite's exit code; a plain pipe would
            # report tail's 0 and silently pass a red suite.
            "set -o pipefail; python3 -m unittest discover -s . -t . 2>&1"
            " | tail -5",
            timeout_sec=60,
        )
        out = (res.get("output") or "") if isinstance(res, dict) else ""
        code = res.get("exit_code", 1) if isinstance(res, dict) else 1
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return [f"red-tests: could not run the test suite"
                f" ({type(exc).__name__}: {exc})"]
    if code == 5 and advisory():
        # unittest found nothing: plain pytest functions or a folder that
        # is not a package. Let pytest look before calling the suite red.
        try:
            res = await session.exec(
                "set -o pipefail; python3 -c 'import pytest' 2>/dev/null"
                " || exit 99; python3 -m pytest -q -p no:cacheprovider "
                + " ".join(shlex.quote(p) for p in test_files[:10])
                + " 2>&1 | tail -5", timeout_sec=60)
            code = res.get("exit_code", 1)
            out = res.get("output") or ""
        except taskbridge.Cancelled:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            return []
        if code in (5, 99):
            return []
    if code == 0:
        return []
    tail = " | ".join(ln.strip() for ln in out.strip().splitlines()[-3:]
                      if ln.strip())
    return [
        "red-tests: the delivered test suite does not pass (exit "
        f"{code}){': ' + tail[:220] if tail else ''}; fix the module or the"
        " tests before delivery"
    ]


# ---------------------------------------------------------------------------
# Gate 4: JSON type gate
# ---------------------------------------------------------------------------
_UNIT_KEY_RX = re.compile(
    r"_(mm|cm|km|m|kN|MN|N|kNm|kN_m|MPa|GPa|kPa|Pa|kW|MW|GW|W|kVA|kV|V|kA|A"
    r"|kWh|MWh|Wh|kg|g|t|m3|m2|L|s|min|h|degC|degF|deg|percent|pct|ohm)"
    r"(?:_(?:endA|endB|max|min|total|req|reqd|allow|limit|calc|design|actual|net|gross|init|final))?$",
    re.I,
)
_BOOL_KEY_RX = re.compile(r"_(ok|passed|pass|valid|satisfied|compliant)$", re.I)


def _json_key_gaps(path, data, prefix=""):
    """Renders type gaps recursively for one parsed JSON deliverable."""
    gaps = []
    if isinstance(data, list):
        for idx, item in enumerate(data):
            gaps += _json_key_gaps(path, item, f"{prefix}[{idx}]")
        return gaps
    if not isinstance(data, dict):
        return gaps
    for key, value in data.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if _UNIT_KEY_RX.search(key) and isinstance(value, bool):
            gaps.append(
                f"json-types: {path} key \"{full_key}\" holds a boolean"
                f" ({value}); unit-suffixed keys must carry JSON numbers"
            )
        elif _UNIT_KEY_RX.search(key) and isinstance(value, str):
            stripped = value.strip()
            try:
                parsed_num = float(stripped.replace(",", "."))
            except ValueError:
                continue  # not numeric at all: not this gate's business
            if not math.isfinite(parsed_num):
                gaps.append(
                    f"json-types: {path} key \"{full_key}\" holds non-finite"
                    f" string \"{value}\"; use a finite JSON number"
                )
            else:
                gaps.append(
                    f"json-types: {path} key \"{full_key}\" holds the string"
                    f" \"{value}\"; unit-suffixed keys must carry JSON numbers"
                    " (graders parse them numerically)"
                )
        elif _BOOL_KEY_RX.search(key) and isinstance(value, str) and \
                value.strip().lower() in ("true", "false"):
            gaps.append(
                f"json-types: {path} key \"{full_key}\" holds the string"
                f" \"{value}\"; use a JSON boolean (true/false)"
            )
        elif isinstance(value, (dict, list)):
            gaps += _json_key_gaps(path, value, full_key)
    return gaps


async def json_type_gaps(session, paths):
    """Unit-suffixed JSON keys must hold numbers (and ``*_ok`` keys booleans).

    Args:
      session: Active ``taskbridge.Session`` (read_file).
      paths: Deliverable paths found on disk.

    Returns:
      Gap strings; empty when every unit-suffixed key carries a proper
      JSON number and every ``*_ok``-style key a boolean. Non-JSON
      deliverables, unparseable files, and unreadable paths are silently
      skipped (the format checks own those failures).
    """
    if not _enabled():
        return []
    gaps = []
    for path in (paths or []):
        if not path.lower().endswith(".json"):
            continue
        try:
            raw = await session.read_file(path)
            if len(raw) > 2_000_000:
                continue
            data = json.loads(raw.decode("utf-8", "replace"))
        except taskbridge.Cancelled:
            raise
        except Exception:  # pylint: disable=broad-exception-caught  # nosec B112
            # an unreadable or non-JSON deliverable is the format checks'
            # business; the type gate stays silent rather than false-fire
            continue
        if isinstance(data, (dict, list)):
            gaps += _json_key_gaps(path, data)
    return gaps


# ---------------------------------------------------------------------------
# Gate 5: final-message hygiene
# ---------------------------------------------------------------------------
_TOOLCALL_LEAD_RX = re.compile(
    r'^\s*(?:\{\s*"tool_calls"|<tool_call>|<function_calls>)')
_NAMED_LEAD_RX = re.compile(r'^\s*\{\s*"(?:name|tool|function)"')
_CALL_ARGS_RX = re.compile(
    r'"(?:arguments|parameters|parameters_json|args|tool_input|input)"\s*:')
_PSEUDO_TOOLCALL_RX = re.compile(r'"tool_calls"\s*:')


def final_message_usable(text):
    """Whether `text` can stand as the grader-facing final message.

    Args:
      text: The candidate final message.

    Returns:
      True for ordinary prose. False for an empty body, a leaked
      tool-call JSON blob (the model answered with tool calls at the
      wrap-up and the transport surfaced them as text), or a body made
      only of fenced code blocks carrying a tool-call payload with no
      prose around it — all three observed once as a grader-facing
      summary; the evidence footer is the better message in each case.
    """
    s = (text or "").strip()
    if not s:
        return False
    if _TOOLCALL_LEAD_RX.match(s):
        return False
    if _NAMED_LEAD_RX.match(s) and _CALL_ARGS_RX.search(s):
        return False  # a bare {"name": ...} object can be a real answer
    outside = re.sub(r"```[\s\S]*?```", "", s).strip()
    if not outside and _PSEUDO_TOOLCALL_RX.search(s):
        return False
    return True


# ---------------------------------------------------------------------------
# Gate 6: citation existence (research tasks)
# ---------------------------------------------------------------------------
_CITE_FILE_RX = re.compile(
    # No spaces in the name: a space-allowing class swallows prose ("30 MPa
    # per spec.md" would match "0 MPa per spec.md" as a "file").
    r"\b[\w\u064B-\u0652\u0670\u0640][\w\u064B-\u0652\u0670\u0640.\-]*\.(?:txt|csv|md|json|pdf|xlsx?|xlsm|docx?|pptx?|eml"
    r"|ifc|dxf|xml|html|zip)\b",
    re.I,
)
_RESEARCH_FLAG_RX = re.compile(
    r"\b(?:cite|citation|sources|cross-reference|which document"
    r"|correspondence|document review|questions below|answer each)\b"
    r"|استشهاد|المراسلات|مراجعة الوثائق",
    re.I,
)
_MAX_CITATION_GAPS = 5
_CITE_TAIL_RX = re.compile(
    r"\b[\w\u064B-\u0652\u0670\u0640][\w\u064B-\u0652\u0670\u0640.\-]*\.\w+$")


async def citation_gaps(session, paths, instruction, text, known_members=()):
    """Cited files in a research deliverable must exist in the project.

    A research answer cites its sources; a citation naming a file that is
    not in the container is a fabricated reference — exactly the class of
    failure the rubric judge punishes hardest (an answer built on a
    document the project never had). Fires only when the task is
    research-flagged (instruction terms or the ``research`` discipline)
    and the deliverable actually cites file names; silence otherwise.

    Args:
      session: Active ``taskbridge.Session`` (one bounded exec listing).
      paths: Deliverable paths (for the gap message).
      instruction: The task instruction text.
      text: Concatenated text of the text-format deliverables.
      known_members: Names of files packed inside delivered archives.

    Returns:
      Gap strings, capped at :data:`_MAX_CITATION_GAPS`; empty when the
      task is not research-flagged, the deliverables cite nothing, or
      every cited file exists.
    """
    if not _enabled():
        return []
    if not (instruction and text):
        return []
    flagged = bool(_RESEARCH_FLAG_RX.search(instruction))
    if not flagged:
        try:
            flagged = disciplines.detect(instruction) == "research"
        except Exception:  # pylint: disable=broad-exception-caught
            flagged = False
    if not flagged:
        return []
    cited = []
    for m in _CITE_FILE_RX.finditer(text[:400000]):
        name = m.group(0).strip().lower()
        if name not in cited:
            cited.append(name)
    if not cited:
        return []
    try:
        res = await session.exec(
            "find . -type f -not -path './.git/*' 2>/dev/null | head -5000",
            timeout_sec=30,
        )
        out = (res.get("output") or "") if isinstance(res, dict) else ""
        lines = [ln.strip().lstrip("./").lower() for ln in out.splitlines() if ln.strip()]
        if len(lines) >= 5000:
            return []  # truncated listing: stay silent rather than false-fire
        known = {os.path.basename(p) for p in lines}
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return [f"citation: could not list project files to check citations"
                f" ({type(exc).__name__}: {exc})"]
    if not known:
        return []
    gaps = []
    # "Site Plan (rev B).pdf" is cited whole; only its last word matched.
    tails = {m.group(0) for n in known
             for m in [_CITE_TAIL_RX.search(n)] if m and m.start() > 0}
    deliverable_names = {os.path.basename(p).lower()
                         for p in [*(paths or []), *(known_members or ())]}
    for name in cited:
        if len(gaps) >= _MAX_CITATION_GAPS:
            break
        if name in known or name in deliverable_names or name in tails:
            continue
        gaps.append(
            f"citation: \"{name}\" is cited in the deliverables but no such"
            " file exists in the project; fix the citation (a fabricated"
            " reference fails the underlying claim)"
        )
    return gaps


_CROSS_FILE_EXTS = (".md", ".txt", ".json", ".csv")
_MAX_CROSS_FILE_FILES = 12
_MAX_CROSS_FILE_BYTES = 200_000
_MAX_CROSS_FILE_GAPS = 6
_JSON_UNIT_SUFFIX_TO_UNIT = (
    ("_m3_s", "m^3/s"), ("_m3s", "m^3/s"), ("_l_s", "L/s"),
    ("_knm", "kN*m"), ("_mpa", "MPa"), ("_kpa", "kPa"),
    ("_mm", "mm"), ("_cm", "cm"), ("_m3", "m^3"), ("_m2", "m^2"),
    ("_kn", "kN"), ("_pa", "Pa"), ("_kw", "kW"), ("_mw", "MW"),
    ("_kv", "kV"), ("_ka", "kA"), ("_m", "m"), ("_w", "W"),
    ("_v", "V"), ("_a", "A"),
)


def _flatten_json_claims(node, dims, prefix="", out=None):
    """Collects ``(canonical_key, si_value)`` from unambiguous numeric JSON leaves."""
    if out is None:
        out = {}
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, (dict, list)):
                _flatten_json_claims(v, dims, f"{prefix}.{k}" if prefix else k, out)
            elif isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                kl = k.lower()
                if _NEIGHBOR_RX.search(re.sub(r"[_-]+", " ", kl)):
                    continue
                unit_hint, base = "", kl
                for suf, u_str in _JSON_UNIT_SUFFIX_TO_UNIT:
                    if kl.endswith(suf):
                        unit_hint = u_str
                        base = kl[: -len(suf)]
                        break
                if not unit_hint:
                    continue
                try:
                    si, dim = units.to_si(float(v), units.clean_unit(unit_hint))
                except units.UnitError:
                    continue
                human = re.sub(r"[_-]+", " ", base).strip()
                matched_key = None
                for qk, label_rx in _QUANTITY_LABELS.items():
                    q_dims = dims.get(qk)
                    if not q_dims or not any(units.dim_ok(dim, d) for d in q_dims):
                        continue
                    qkl = qk.lower()
                    if (kl == qkl or base == qkl or kl.startswith(qkl + "_")
                            or label_rx.search(human)):
                        matched_key = qk
                        break
                if matched_key is None:
                    continue
                out.setdefault(matched_key, []).append((si, float(v), unit_hint, dim))
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _flatten_json_claims(item, dims, f"{prefix}[{i}]", out)
    return out


def _single_file_claims(path, text):
    """Returns ``{qty_key: (si, raw_value, unit, dim)}`` for unambiguous values."""
    from . import engineering
    dims = {}
    for prob, keys in _PROBLEM_QUANTITIES.items():
        outs = (engineering.TOOLS.get(prob) or {}).get("outputs") or {}
        for k in keys:
            if k in outs:
                dims.setdefault(k, set()).add(outs[k])

    by_key = {}
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        raw_claims = _flatten_json_claims(data, dims)
        for qk, vals in raw_claims.items():
            uniq = []
            for item in vals:
                if not any(_close(item[0], prev[0], 0.02) for prev in uniq):
                    uniq.append(item)
            if len(uniq) == 1:
                by_key[qk] = uniq[0]
        return by_key

    for qk, label_rx in _QUANTITY_LABELS.items():
        q_dims = dims.get(qk)
        if not q_dims or len(q_dims) != 1:
            continue
        dim = next(iter(q_dims))
        cands = _candidates_near(text[:200_000], label_rx, dim=dim)
        if not cands:
            continue
        triples = _same_dim_values(cands, dim)
        if not triples:
            continue
        # Only keep unambiguous values (skip files comparing multiple options).
        uniq = []
        for si, val, u in triples:
            if not any(_close(si, prev[0], 0.02) for prev in uniq):
                uniq.append((si, val, u, dim))
        if len(uniq) == 1:
            by_key[qk] = uniq[0]
    return by_key


async def cross_file_consistency_gaps(session, paths, solves=()):
    """Flags conflicting values for the same quantity across deliverables."""
    if not _enabled() or not paths:
        return []
    _ = solves
    file_claims = {}
    selected = [
        p for p in paths
        if os.path.splitext(str(p))[1].lower() in _CROSS_FILE_EXTS
    ][:_MAX_CROSS_FILE_FILES]
    if len(selected) < 2:
        return []
    for path in selected:
        try:
            raw = await session.read_file(path)
        except taskbridge.Cancelled:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            continue
        if not raw or len(raw) > _MAX_CROSS_FILE_BYTES:
            continue
        text = raw.decode("utf-8", "replace")
        claims = _single_file_claims(path, text)
        if claims:
            file_claims[path] = claims

    all_keys = sorted({k for c in file_claims.values() for k in c}, key=lambda k: (k in ("delta_free", "delta_load"), k))
    gaps = []
    seen_pairs = set()
    for qk in all_keys:
        if len(gaps) >= _MAX_CROSS_FILE_GAPS:
            break
        entries = [(p, c[qk]) for p, c in file_claims.items() if qk in c]
        if len(entries) < 2:
            continue
        # Compare every entry against the first with matching dimension.
        p0, (si0, v0, u0, dim0) = entries[0]
        for p1, (si1, v1, u1, dim1) in entries[1:]:
            if not units.dim_ok(dim0, dim1):
                continue
            if not _close(si0, si1, 0.02):
                pat = _QUANTITY_LABELS[qk].pattern
                sig = (pat, tuple(sorted((p0, p1))))
                if sig in seen_pairs:
                    break
                seen_pairs.add(sig)
                denom = max(abs(si0), abs(si1), 1e-12)
                pct = abs(si0 - si1) / denom * 100.0
                gaps.append(
                    f'consistency: "{qk}" differs by {pct:.1f}% across '
                    f"{os.path.basename(p0)} ({v0:g} {u0}) and "
                    f"{os.path.basename(p1)} ({v1:g} {u1}); reconcile to one source"
                )
                break
    return gaps

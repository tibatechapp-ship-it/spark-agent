"""Discipline detection and engineering guidance packs.

``detect`` guesses the task's discipline (civil, structural, electrical,
mechanical, or general) from the instruction text and the project's file
names; ``guidance_for`` renders a compact, factual prompt fragment for the
worker role. Signal words are weighted (a term such as "voltage drop" says
more than a bare "load"), short terms match on word boundaries so "duct"
never fires inside "product", and longer terms match as substrings so stems
like "structur" catch "structural". Each pack carries the discipline's
standard units, named checks and formulas, deliverable pitfalls, and the
safety-critical constraints to respect.
"""

import re

from .agentx.language import strip_diacritics

DISCIPLINES = ("civil", "structural", "electrical", "mechanical",
               "coding", "research")

# Weighted signal words: (discipline, ((term, weight), ...)). Terms holding
# a space, digit, dot, or hyphen match as substrings; terms of at most four
# letters match on word boundaries (with an optional plural "s"); longer
# bare terms are stems or specific words and match as substrings.
_SIGNALS = (
    ("structural", (
        ("diaphragm", 3), ("shear wall", 3), ("seismic", 3), ("asce 7", 3),
        ("load combination", 3), ("lrfd", 3), ("aisc", 3), ("aci 318", 3),
        ("girder", 3), ("rebar", 3), ("lateral force", 3),
        ("moment frame", 3), ("braced frame", 3), ("roof deck", 3),
        ("steel deck", 3), ("deflection", 3), ("story drift", 3),
        ("chord force", 3), ("collector", 3), ("masonry", 3),
        ("hold-down", 3), ("anchorage", 3), ("wind load", 2),
        ("wind uplift", 2), ("structur", 2), ("column", 2), ("beam", 2),
        ("steel", 2), ("connection", 2), ("joist", 2), ("truss", 2),
        ("drift", 2), ("composite", 2), ("pile cap", 2), ("footing", 1),
        ("foundation", 1), ("slab", 1), ("axial", 1), ("bending", 1),
        ("shear", 1), ("framing", 1),
        ("انشائي", 3), ("انشائية", 3), ("خرسانة", 2), ("جدار قص", 3),
        ("انبعاج", 3), ("ديافرام", 3), ("حديد تسليح", 3), ("زلزال", 2),
        ("زلازل", 2), ("انحراف", 2), ("كمرة", 3), ("كمرات", 3),
        ("جسر", 2), ("جسور", 2), ("اعمدة", 2), ("عمود", 2), ("بلاطة", 2),
    )),
    ("civil", (
        ("grading", 3), ("drainage", 3), ("stormwater", 3), ("detention", 3),
        ("bearing capacity", 3), ("geotech", 3), ("soil", 3), ("boring", 3),
        ("settlement", 3), ("compaction", 3), ("proctor", 3), ("earthwork", 3),
        ("spillway", 3), ("shoring", 3), ("excavation", 3), ("trench", 3),
        ("pavement", 3), ("subgrade", 3), ("aggregate pier", 3),
        ("quantity takeoff", 3), ("site plan", 3), ("erosion control", 3),
        ("swale", 3), ("culvert", 3), ("manning", 3), ("sewer", 3),
        ("landscape", 3), ("cut and fill", 3), ("overtopping", 3),
        ("method statement", 3), ("construction method", 3),
        ("constructability", 3), ("temporary work", 3), ("formwork", 3),
        ("falsework", 3), ("crane", 3), ("rigging", 3), ("sanitary", 3),
        ("site", 1), ("civil", 2), ("estimate", 2), ("fill", 2),
        ("backfill", 2), ("pad", 2), ("clay", 2), ("silt", 2), ("sand", 2),
        ("groundwater", 2), ("embankment", 2), ("basin", 2), ("weir", 2),
        ("orifice", 2), ("runoff", 2), ("hydrolog", 2), ("borrow", 2),
        ("campus", 2), ("utility", 2), ("utilities", 3), ("survey", 2),
        ("bid", 2), ("dam", 2), ("levee", 2),
        ("مدني", 2), ("مدنية", 2), ("تربة", 3), ("تصريف", 3),
        ("صرف صحي", 3), ("مياه امطار", 3), ("قدرة تحمل", 3), ("هبوط", 2),
        ("دمك", 3), ("ردم", 2), ("حفر", 2), ("حفريات", 3),
        ("ميول", 2), ("تسوية", 2), ("مخطط موقع", 3), ("رصف", 3),
        ("قنوات", 2), ("كميات", 2), ("سد", 2), ("سدود", 2),
    )),
    ("electrical", (
        ("voltage drop", 3), ("ampacity", 3), ("nec", 3), ("feeder", 3),
        ("switchgear", 3), ("switchboard", 3), ("panelboard", 3),
        ("single-line", 3), ("one-line", 3), ("breaker", 3),
        ("overcurrent", 3), ("grounding", 3), ("earthing", 3), ("conduit", 3),
        ("cable tray", 3), ("busway", 3), ("bus duct", 3), ("inverter", 3),
        ("photovoltaic", 3), ("interconnection", 3), ("division 26", 3),
        ("medium-voltage", 3), ("duct bank", 3), ("arc flash", 3),
        ("short circuit", 3), ("fault current", 3), ("protective relay", 3),
        ("transformer", 3), ("ground grid", 3), ("load schedule", 3),
        ("demand factor", 3), ("derating", 3), ("service entrance", 3),
        ("electric", 2), ("voltage", 2), ("conductor", 2), ("cable", 1),
        ("panel", 2), ("circuit", 2), ("solar", 2), ("pv", 3), ("kva", 2),
        ("kv", 2), ("kw", 2), ("energiz", 2), ("backfeed", 2),
        ("distribution", 2), ("metering", 2), ("impedance", 2),
        ("harmonic", 2), ("power factor", 2), ("disconnect", 2),
        ("load", 1), ("current", 1), ("power", 1), ("phase", 1),
        ("wire", 1), ("wiring", 1), ("device", 1), ("relay", 1),
        ("كهربائي", 3), ("كهربائية", 3), ("هبوط الجهد", 3), ("جهد", 2),
        ("تيار", 2), ("قصر", 2), ("محول", 3), ("محولات", 3),
        ("لوحة توزيع", 3), ("قاطع", 2), ("قواطع", 2), ("كابل", 2),
        ("كابلات", 2), ("تاريض", 3), ("طاقة شمسية", 3), ("معامل قدرة", 3),
        ("امبير", 2), ("فولت", 2), ("مغذي", 3), ("مغذيات", 3),
    )),
    ("mechanical", (
        ("hvac", 3), ("chiller", 3), ("ahu", 3), ("air handler", 3),
        ("cooling tower", 3), ("chilled water", 3), ("condenser water", 3),
        ("heat rejection", 3), ("heat exchanger", 3), ("duct", 3),
        ("ductwork", 3), ("ducting", 3), ("airflow", 3), ("refrigerant", 3),
        ("compressor", 3), ("condenser", 3), ("evaporator", 3), ("mep", 1),
        ("cfd", 3), ("fire simulation", 3), ("furnace test", 3),
        ("fire resistance", 3), ("flushing", 3),
        ("passivation", 3), ("process cooling", 3), ("cooling load", 3),
        ("heat load", 3), ("thermal load", 3), ("mesh", 3),
        ("large-eddy", 3), ("hrr", 3), ("sprinkler", 3), ("cooling", 2),
        ("heating", 2), ("ventilation", 2), ("ventilat", 2), ("ashrae", 2),
        ("pump", 2), ("pipe", 2), ("piping", 2), ("pipeline", 2),
        ("flow rate", 2), ("thermal", 2), ("heat transfer", 2),
        ("pressure drop", 2), ("mechanical", 2), ("wet bulb", 2),
        ("fan", 2), ("coil", 2), ("valve", 2), ("hydronic", 2), ("steam", 2),
        ("boiler", 2), ("tank", 2), ("vessel", 2), ("velocity", 2),
        ("turbulence", 2), ("convergence", 2), ("steady-state", 2),
        ("btu", 2), ("clash", 3), ("cooling water", 2), ("water", 1),
        ("temperature", 1), ("heat", 1), ("flow", 1), ("energy", 1),
        ("efficiency", 1), ("fluid", 1),
        ("ميكانيكي", 3), ("ميكانيكية", 3), ("تبريد", 3), ("تكييف", 3),
        ("تهوية", 3), ("مضخة", 3), ("مضخات", 3), ("مجاري هواء", 3),
        ("دكت", 3), ("مبادل حراري", 3), ("برج تبريد", 3), ("حمل حراري", 3),
        ("تدفئة", 3), ("ضغط", 2), ("تدفق", 2), ("انابيب", 2),
        ("غلاية", 3), ("ضاغط", 3), ("تشيلر", 3), ("محاكاة حريق", 3),
    )),
    ("coding", (
        ("python", 3), ("pytest", 3), ("unittest", 3), ("unit test", 3),
        ("test suite", 3), ("edge case", 3), ("regex", 2), ("parse", 2),
        ("parser", 3), ("module", 2), ("library", 2), ("api", 2),
        ("script", 2), ("function", 1), ("class", 1), ("code", 1),
        ("stdlib", 3), ("برمجة", 3), ("كود", 2),
        ("وحدة برمجية", 3), ("اختبار", 1),
    )),
    ("research", (
        ("which document", 3), ("cite", 3), ("citation", 3), ("sources", 3),
        ("cross-reference", 3), ("superseded", 3),
        ("per the register", 3), ("rfi", 3), ("transmittal", 3),
        ("submittal log", 3), ("correspondence", 3), ("email", 2),
        ("memorandum", 2), ("questions below", 3), ("answer each", 3),
        ("document review", 3), ("استشهاد", 3), ("مصدر", 2),
        ("مراسلات", 3), ("أي مستند", 3), ("الوثائق", 2),
    )),
)

_AR_ALEF_RE = re.compile(r"[أإآ]")
_AR_TATWEEL_RE = re.compile(r"\u0640")


def _normalize_text(raw):
    """Lowercases text and folds Arabic diacritics, tatweel, and alef forms."""
    cleaned = strip_diacritics(raw).lower()
    cleaned = _AR_TATWEEL_RE.sub("", cleaned)
    return _AR_ALEF_RE.sub("ا", cleaned)

_BOUNDARY = {}


def _matches(term, text, flat):
    """Whether `term` occurs in `text` under the term's matching rule.

  Args:
    term: Signal term (lowercase).
    text: Lowercase haystack (instruction plus file paths).
    flat: `text` with hyphens opened to spaces, so "chilled water" also
      matches "chilled-water".

  Returns:
    True when the term is present.
  """
    if any(ch in term for ch in " -0123456789."):
        return term.replace("-", " ") in flat
    if len(term) <= 4:
        pattern = _BOUNDARY.get(term)
        if pattern is None:
            if term.isascii():
                # An optional plural "s" is allowed unless the term ends in one
                # (so "les" never matches "less").
                plural = "" if term.endswith("s") else "s?"
                pattern = re.compile(
                    r"(?<![a-z0-9])" + re.escape(term) + plural + r"(?![a-z0-9])"
                )
            else:
                # Non-ASCII short terms (e.g. Arabic "سد", "حفر") use Unicode
                # letter/digit boundaries with no English plural suffix.
                pattern = re.compile(
                    r"(?<![a-z0-9\u0600-\u06FF])"
                    + re.escape(term)
                    + r"(?![a-z0-9\u0600-\u06FF])"
                )
            _BOUNDARY[term] = pattern
        return pattern.search(text) is not None
    return term in text


_NAME_BONUS = 4
_ROLE_BONUS = 12
_REPEAT_CAP = 2
_REPEAT_TOTAL_CAP = 4
_OWN_NAMES = {
    d: re.compile(r"(?<![a-z])" + d + r"(?![a-z])")
    for d in ("civil", "structural", "electrical", "mechanical")
}
# The role phrase of an opening statement such as "You are the electrical
# estimator for ..." or "As a structural engineer, ...".
_ROLE_RE = re.compile(
    r"(?:\byou(?: are|'re|’re| will act as| act as| work as)\s+(?:an?|the)\s+"
    r"|\b(?:act|acting|work|working|serve|serving) as\s+(?:an?|the)\s+"
    r"|(?:^|[.!?:]\s+|\n)\W*as\s+(?:an?|the)\s+)"
    r"((?:(?!\b(?:for|on|at|with|in|to|who|and|reviewing|supporting)\b)[\w&/-]+\s*){1,4})"
)


def _count(term, text, flat):
    """Occurrences of `term`, counted the way :func:`_matches` finds it."""
    if any(ch in term for ch in " -0123456789."):
        return flat.count(term.replace("-", " "))
    if len(term) <= 4:
        return len(_BOUNDARY[term].findall(text))
    return text.count(term)


def _scores(instruction, paths=()):
    """Signal scores per discipline, shared by detect() and ranked()."""
    own = _normalize_text(instruction)
    own_flat = own.replace("-", " ")
    text = _normalize_text(" ".join((instruction,) + tuple(paths)))
    flat = text.replace("-", " ")
    role = _ROLE_RE.search(own[:2000])
    scores = {}
    for discipline, signals in _SIGNALS:
        score = repeats = 0
        for term, weight in signals:
            if not _matches(term, text, flat):
                continue
            score += weight
            if weight >= 3:  # only distinctive terms earn a repeat bonus
                repeats += min(_REPEAT_CAP, max(0, _count(term, own, own_flat) - 1))
        score += min(_REPEAT_TOTAL_CAP, repeats)
        name = _OWN_NAMES.get(discipline)
        if name is not None:
            if name.search(own):
                score += _NAME_BONUS
            if role and name.search(role.group(1)):
                score += _ROLE_BONUS
        scores[discipline] = score
    return scores


def detect(instruction, paths=()):
    """Guesses the discipline of a task from its instruction and files.

  Args:
    instruction: The task instruction text.
    paths: Project file paths (strings), for extra keyword signal.

  Returns:
    One of :data:`DISCIPLINES`, or "general" when nothing matches.
  """
    scores = _scores(instruction, paths)
    best = max(DISCIPLINES, key=lambda d: scores[d])
    return best if scores[best] > 0 else "general"


_PACKS = {
    "civil": (
        "Civil checks. Units: m, mm, kPa, kN/m³, m³. Bearing: Terzaghi"
        " qult = c·Nc + γ·Df·Nq + 0.5·γ·B·Nγ with allowable bearing ≤ qult/3;"
        " settlement from boring-log strata (consolidation"
        " s = Cc·H/(1+e0)·log((σ'0+Δσ)/σ'0)) against the project's limits."
        " Grading and drainage: minimum slopes about 1–2% to positive"
        " drainage; spillway/weir Q = C·L·H^1.5, pipes by Manning"
        " Q = (1/n)·A·R^(2/3)·S^(1/2) (1.49/n in US customary). Reconcile quantity takeoffs and"
        " earthwork volumes (average end area) to the plans; compaction as a"
        " percent of maximum dry density per the project spec. Deliverable"
        " pitfalls: exact requested path and format; reuse provided"
        " templates; state units and assumptions. Safety-critical:"
        " groundwater and excavation stability, spillway capacity, utility"
        " clearance."
    ),
    "structural": (
        "Structural checks. Units: kN, kN·m, kPa, MPa, mm. Combine loads per"
        " ASCE 7 (LRFD: 1.2D+1.6L+0.5(Lr or S or R); 1.2D+1.0E+0.2S;"
        " 1.2D+1.0W+0.5S, or ASD). Check every member, connection, and deck"
        " fastener for demand ≤ capacity: φMn ≥ Mu, φVn ≥ Vu, φPn ≥ Pu"
        " (AISC 360, ACI 318). Diaphragm unit shear v = V/b; chord force"
        " T = M/b; story drift ≤ 0.02·hsx; deflection ≤ L/360 live load,"
        " L/240 total. Take capacities from the standards and tables"
        " provided, never memory. Deliverable pitfalls: write the exact"
        " requested path and format; reuse provided templates; show"
        " formulas, units, and assumptions. Safety-critical: complete load"
        " paths, connection and bearing capacity, code drift and deflection"
        " limits."
    ),
    "electrical": (
        "Electrical checks. Units: V, A, kW, kVA, Ω, m. Aggregate loads per"
        " the task's basis, else NEC 220; continuous loads ×1.25 (NEC"
        " 215.2, 210.20) unless the task sets another basis. Voltage drop VD ≈ 2·L·I·(R·cosφ+X·sinφ) single-phase,"
        " √3·L·I·(R·cosφ+X·sinφ) three-phase; keep ≈3% branch, 5% combined (NEC 215.2, 210.19"
        " notes). Ampacity from NEC 310.15 tables with ambient-temperature"
        " and conduit-fill derating; kVA = kW/pf. Verify protection ratings,"
        " available fault current, and coordination; carry kV class"
        " verbatim. Deliverable pitfalls: write the exact requested path and"
        " format; reuse provided workbook templates; keep Office files"
        " valid. Safety-critical: energization or backfeed only after"
        " interconnection requirements clear; lockout/tagout; arc-flash"
        " boundaries and clearances."
    ),
    "mechanical": (
        "Mechanical checks. Units: kW, L/s, kPa, °C, kg/s. Heat balance"
        " Q = ṁ·cp·ΔT; equipment capacity ≥ peak load plus any required margin. Pressure"
        " drop ΔP = f·(L/D)·(ρ·v²/2) (Darcy); pump power P = ρ·g·H·Q/η"
        " checked against the pump curve; cooling tower approach ="
        " cold-water temperature − wet bulb. Apply ASHRAE 90.1 efficiencies"
        " and 62.1 ventilation minimums. Fire/CFD: fire size"
        " D* = (Q̇/(ρ∞·cp·T∞·√g))^(2/5), resolve D*/δx ≈ 4–16, and confirm"
        " solver convergence before trusting results. Deliverable pitfalls:"
        " write the exact requested path and format; reuse provided"
        " templates; keep Office deliverables valid. Safety-critical: flush"
        " and passivation chemistry limits, interlocks, pressure and"
        " temperature ratings."
    ),
    "coding": (
        "Coding discipline. stdlib-only Python 3 unless the task says"
        " otherwise; every claim about behavior backed by a test that"
        " exercises it. Structure: small pure functions, explicit returns,"
        " no bare except, no global state. Test-first order: write the"
        " tests from the specification (including edge cases: empty input,"
        " escaped characters, ragged/oversized rows, no-match inputs),"
        " watch them fail, then implement. Run the suite in the container"
        " (python3 -m unittest) and capture its output; a delivered test"
        " suite that does not pass fails the red-test gate. Deliverable"
        " pitfalls: exact requested paths; the module imports cleanly on a"
        " fresh interpreter; no debug prints; report the test command and"
        " its exit status. Safety-critical: never claim tests pass without"
        " running them in this container."
    ),
    "research": (
        "Document-research discipline. Every answer carries its citation:"
        " the exact file name and the place in it (section, subject line,"
        " row, item number). Dates decide: when documents conflict, the"
        " most recent one governs — check dates before answering, and say"
        " which document establishes currency when a register lags behind"
        " correspondence. Distinguish provided input files (read from,"
        " given, per) from deliverables the task asks you to produce."
        " Cross-check related documents (register vs emails vs RFI log)"
        " and note supersessions explicitly. Deliverable pitfalls: answer"
        " every question asked, in order, at the exact requested path;"
        " never cite a file you did not open; quote the decisive sentence"
        " when wording decides. Safety-critical: an answer without a"
        " verifiable citation is not engineered."
    ),
}


def guidance_for(instruction, paths=()):
    """Renders the primary discipline guidance pack (60-120 words), or \"\"."""
    return _PACKS.get(detect(instruction, paths), "")


def multi_guidance_for(instruction, paths=()):
    """Renders primary + optional secondary discipline packs + PLE G=1 gate."""
    primary = detect(instruction, paths)
    parts = []
    if primary in _PACKS:
        parts.append(_PACKS[primary])
    secondary = detect_secondary(instruction, paths)
    if secondary and secondary in _PACKS and secondary != primary:
        parts.append("Cross-discipline check — " + _PACKS[secondary])
    if parts:
        parts.insert(0, PRECEDENCE_NOTE)
    parts.append(PLE_GATE_NOTE.strip())
    return "\n\n".join(parts)


PRECEDENCE_NOTE = (
    "The notes below are generic reminders. The task instruction, its"
    " criteria, and the project documents override them wherever they differ."
)

PLE_GATE_NOTE = (
    " Scoring: follow the criteria this task states. On design and"
    " optimization tasks, first satisfy EVERY hard safety, code, clearance,"
    " and unit constraint (some tasks score s = 0.4*p + 0.6*G*O'; G=1 needs all, and one"
    " broken hard constraint caps the score at 0.4), then optimize exactly"
    " the objective the task names. When that objective is least cost, mass,"
    " or length, extra margin beyond the requirement loses points. Record"
    " checks with check_constraint. On review, audit, or reply tasks, a"
    " violation in the existing design is a finding to report"
    " (kind=finding), not something to fix. Verify whether deliverables"
    " must be packaged into submission.zip."
)


def ranked(instruction, paths=()):
    """Returns disciplines sorted by signal score descending."""
    scores = _scores(instruction, paths)
    return sorted(
        ((s, d) for d, s in scores.items() if s > 0),
        key=lambda item: (-item[0], item[1]),
    )


def detect_secondary(instruction, paths=(), min_ratio=0.45):
    """Returns a secondary discipline when a task spans two domains."""
    hits = ranked(instruction, paths)
    if len(hits) < 2:
        return None
    top_score, _ = hits[0]
    sec_score, sec_name = hits[1]
    return sec_name if sec_score >= top_score * min_ratio else None

"""Discipline detection and engineering guidance packs.

``detect`` guesses the task's discipline (civil, structural, electrical,
mechanical, or general) from the instruction text and the project's file
names; ``guidance_for`` renders a short, factual prompt fragment for the
worker role. The baseline uses keyword tables; the engineering stage
replaces the packs with reviewed per-discipline checklists (units, common
calculations, codes, and deliverable pitfalls) keyed to the PLE task
families.
"""

DISCIPLINES = ("civil", "structural", "electrical", "mechanical")

# Keyword table: (discipline, keywords) in priority order.
_KEYWORDS = (
    ("structural", (
        "structur", "seismic", "wind", "diaphragm", "shear wall", "column",
        "beam", "girder", "foundation", "footing", "steel", "concrete",
        "rebar", "moment", "axial", "deflection", "AISC", "ACI", "ASCE 7",
    )),
    ("civil", (
        "site", "grading", "drainage", "settlement", "bearing capacity",
        "soil", "geotech", "boring", "excavation", "shoring", "spillway",
        "detention", "pavement", "earthwork", "compaction", "utility",
        "sewer", "stormwater", "estimate", "quantity",
    )),
    ("electrical", (
        "electric", "voltage", "cable", "conductor", "load", "panel",
        "switchgear", "breaker", "grounding", "earthing", "energiz",
        "photovoltaic", "solar", "inverter", "kVA", "kW", "ampacity",
        "NEC", "IEEE", "single-line", "one-line", "MV", "LV",
    )),
    ("mechanical", (
        "hvac", "cooling", "chiller", "ahu", "duct", "pipe", "pump",
        "flow", "thermal", "heat", "refrigerat", "cfd", "mesh", "tank",
        "pressure", "mechanical", "ashrae", "ventilat", "flush",
    )),
)


def detect(instruction, paths=()):
  """Guesses the discipline of a task from its instruction and files.

  Args:
    instruction: The task instruction text.
    paths: Project file paths (strings), for extra keyword signal.

  Returns:
    One of :data:`DISCIPLINES`, or "general" when nothing matches.
  """
  text = " ".join((instruction,) + tuple(paths)).lower()
  scores = {
      d: sum(1 for kw in kws if kw.lower() in text) for d, kws in _KEYWORDS
  }
  best = max(scores, key=lambda d: scores[d])
  return best if scores[best] > 0 else "general"


_PACKS = {
    "civil": (
        "Civil engineering task. Check: soil parameters against boring logs;\n"
        "settlement and bearing against allowable limits; drainage paths and\n"
        "gradients; quantities against the drawing set. State units (m, mm,\n"
        "kPa, kN) in every result."
    ),
    "structural": (
        "Structural engineering task. Check: load combinations per the code\n"
        "the task names; member and connection capacity vs. demand; deflection\n"
        "and drift limits; seismic/wind parameters against the site data.\n"
        "State units (kN, kPa, mm) in every result."
    ),
    "electrical": (
        "Electrical engineering task. Check: load sums against panel and\n"
        "feeder capacities; voltage drop against limits; cable ampacity and\n"
        "derating against the install conditions; protection coordination.\n"
        "State units (V, A, kW, kVA, km, m) in every result."
    ),
    "mechanical": (
        "Mechanical engineering task. Check: loads and flows against equipment\n"
        "capacity; pressure drops; temperatures and heat balance; physical\n"
        "clearances and clashes. State units (kW, L/s, Pa, C, m) in every\n"
        "result."
    ),
}


def guidance_for(instruction, paths=()):
  """Renders the discipline guidance fragment for the worker prompt.

  Args:
    instruction: The task instruction text.
    paths: Project file paths for the detection signal.

  Returns:
    A short guidance string for the detected discipline, or "".
  """
  return _PACKS.get(detect(instruction, paths), "")

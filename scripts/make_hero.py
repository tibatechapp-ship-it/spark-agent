#!/usr/bin/env python3
"""Generates docs/assets/hero.svg: the README banner with a moving belt.

The banner keeps the repository's visual identity (navy, amber, grid) and
adds two restrained animations that render inside GitHub's <img> embedding:
a pulse travelling the five-stage pipeline, and a belt of chips scrolling
continuously through what the harness does and what the benchmark carries.
Every chip is backed by the code or by the official task list; nothing in
the belt is a count that would drift.

Run from the repository root:  python3 scripts/make_hero.py
"""

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets" / "hero.svg"

W, H = 1280, 420
SANS = "Inter, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "'JetBrains Mono', Consolas, Menlo, monospace"

# Pipeline stages, left to right (spark/pipeline.py).
STAGES = ("ORIENT", "PLAN", "WORK", "VERIFY", "FIX")
TRACK_X0, TRACK_X1, TRACK_Y = 74, 870, 262

# Belt items: (text, kind). "bench" = what PLE-Bench carries, drawn from the
# 29 official dev-set task ids; "spark" = what the harness does.
BELT = (
    ("PLE-BENCH 2027", "bench"),
    ("29 OFFICIAL TASKS", "bench"),
    ("MEP ROUTING", "bench"),
    ("INDEPENDENT VERIFICATION", "spark"),
    ("FIRE PROTECTION", "bench"),
    ("DIMENSION-CHECKED UNITS", "spark"),
    ("STRUCTURAL FRAMING", "bench"),
    ("EVIDENCE LEDGER", "spark"),
    ("FOUNDATIONS", "bench"),
    ("DRAWING & PDF INSPECTION", "spark"),
    ("POWER DISTRIBUTION", "bench"),
    ("FIX ROUNDS + ROLLBACK", "spark"),
    ("HEAT REJECTION", "bench"),
    ("ALWAYS DELIVERS", "spark"),
    ("SITE & CIVIL", "bench"),
    ("ESTIMATING", "bench"),
    ("SOLAR", "bench"),
    ("PERMITTING", "bench"),
)
CHIP_H, CHIP_GAP, CHIP_PAD, CHIP_FONT = 34, 14, 14, 13
CHAR_W = 8.7  # monospace 13px with 1px letter spacing, approximate


def esc(text):
    return text.replace("&", "&amp;").replace("<", "&lt;")


def chip_width(text):
    return CHIP_PAD * 2 + 12 + 10 + round(len(text) * CHAR_W)


def belt_copy():
    """One copy of the belt; returns (markup, width)."""
    parts, x = [], 0
    for text, kind in BELT:
        w = chip_width(text)
        if kind == "bench":
            fill, stroke, color = "url(#ac)", "#7a4a1c", "#ffd79a"
            icon = (f'<circle cx="{x + CHIP_PAD + 5}" cy="0" r="5" '
                    'fill="url(#ac)"/>')
        else:
            fill, stroke, color = "#ffffff", "#34425f", "#c3cde0"
            fill_op, icon_op = ".05", ".9"
            icon = (f'<rect x="{x + CHIP_PAD + 1}" y="-4.5" width="9" '
                    f'height="9" rx="2" fill="none" stroke="#8fb3ff" '
                    f'stroke-opacity="{icon_op}" stroke-width="1.5"/>')
        if kind == "bench":
            body = (f'<rect x="{x}" y="{-CHIP_H / 2}" width="{w}" height="{CHIP_H}" '
                    f'rx="{CHIP_H / 2}" fill="{fill}" fill-opacity=".14" '
                    f'stroke="{stroke}"/>')
        else:
            body = (f'<rect x="{x}" y="{-CHIP_H / 2}" width="{w}" height="{CHIP_H}" '
                    f'rx="{CHIP_H / 2}" fill="{fill}" fill-opacity="{fill_op}" '
                    f'stroke="{stroke}"/>')
        parts.append(
            f'<g>{body}{icon}'
            f'<text x="{x + CHIP_PAD + 22}" y="4.5" font-size="{CHIP_FONT}" '
            f'fill="{color}" font-weight="600" font-family="{MONO}" '
            f'letter-spacing="1">{esc(text)}</text></g>')
        x += w + CHIP_GAP
    return "".join(parts), x


def main():
    copy, copy_w = belt_copy()
    dur = round(copy_w / 72, 1)  # pixels per second: a calm walk
    spacing = (TRACK_X1 - TRACK_X0) / (len(STAGES) - 1)
    nodes = []
    for index, name in enumerate(STAGES):
        cx = round(TRACK_X0 + index * spacing, 1)
        delay = round(index * 4 / (len(STAGES) - 1), 2)
        nodes.append(
            f'<circle cx="{cx}" cy="{TRACK_Y}" r="17" fill="url(#ac)" '
            f'fill-opacity=".35" opacity="0"><animate attributeName="opacity" values="0;1;0;0" '
            f'keyTimes="0;.1;.3;1" dur="4s" begin="{delay}s" repeatCount="indefinite"/>'
            f'</circle>'
            f'<circle cx="{cx}" cy="{TRACK_Y}" r="7" fill="#0b1020" stroke="#ffb020" '
            f'stroke-width="2"/>'
            f'<text x="{cx}" y="{TRACK_Y + 30}" font-size="12" fill="#c3cde0" '
            f'font-weight="700" text-anchor="middle" font-family="{MONO}" '
            f'letter-spacing="2">{name}</text>')
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
<defs>
<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0b1020"/><stop offset="1" stop-color="#111a2e"/></linearGradient>
<linearGradient id="ac" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#ffb020"/><stop offset="1" stop-color="#ff6a3d"/></linearGradient>
<radialGradient id="gl"><stop offset="0" stop-color="#ff8a2a" stop-opacity=".28"/><stop offset="1" stop-color="#ff8a2a" stop-opacity="0"/></radialGradient>
<pattern id="g" width="32" height="32" patternUnits="userSpaceOnUse"><path d="M32 0H0V32" fill="none" stroke="#8fb3ff" stroke-opacity=".07"/></pattern>
<linearGradient id="fade" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".07" stop-color="#fff"/><stop offset=".93" stop-color="#fff"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
<mask id="beltMask"><rect x="0" y="336" width="{W}" height="64" fill="url(#fade)"/></mask>
<clipPath id="round"><rect width="{W}" height="{H}" rx="20"/></clipPath>
</defs>
<rect width="{W}" height="{H}" rx="20" fill="url(#bg)"/><rect width="{W}" height="{H}" rx="20" fill="url(#g)"/><rect x=".5" y=".5" width="{W - 1}" height="{H - 1}" rx="20" fill="none" stroke="#26324d"/>
<circle cx="1010" cy="190" r="260" fill="url(#gl)"/>
<g clip-path="url(#round)">
<rect x="0" y="336" width="{W}" height="64" fill="#ffffff" fill-opacity=".03"/>
<line x1="0" y1="336" x2="{W}" y2="336" stroke="#26324d"/>
<g mask="url(#beltMask)"><g transform="translate(0 368)">
<g><animateTransform attributeName="transform" type="translate" from="0 0" to="{-copy_w} 0" dur="{dur}s" repeatCount="indefinite"/>{copy}</g>
<g transform="translate({copy_w} 0)">{copy}</g>
</g></g>
</g>
<rect x="72" y="78" width="64" height="64" rx="16" fill="url(#ac)"/><path d="M110 90L88 116h14l-4 16 22-26h-14z" fill="#0b1020"/>
<text x="156" y="128" font-size="64" fill="#ffffff" font-weight="800" font-family="{SANS}">SPARK Agent</text>
<text x="74" y="196" font-size="26" fill="#c3cde0" font-family="{SANS}">A self-checking agent harness for physical engineering</text>
<text x="74" y="234" font-size="20" fill="#8b98b3" font-family="{SANS}">Plans the work, computes with code, and verifies every deliverable.</text>
<polygon points="920,270 1000,320 1120,270 1040,220" fill="#5b8cff" fill-opacity="0.16" stroke="#5b8cff" stroke-width="2" stroke-linejoin="round"/>
<polygon points="920,208 1000,258 1120,208 1040,158" fill="#3ecf8e" fill-opacity="0.16" stroke="#3ecf8e" stroke-width="2" stroke-linejoin="round"/>
<polygon points="920,146 1000,196 1120,146 1040,96" fill="#ffb020" fill-opacity="0.16" stroke="#ffb020" stroke-width="2" stroke-linejoin="round"/>
<line x1="{TRACK_X0}" y1="{TRACK_Y}" x2="{TRACK_X1}" y2="{TRACK_Y}" stroke="#26324d" stroke-width="2" stroke-linecap="round"/>
<line x1="{TRACK_X0}" y1="{TRACK_Y}" x2="{TRACK_X1}" y2="{TRACK_Y}" stroke="#ff9a2a" stroke-width="9" stroke-linecap="round" stroke-opacity=".22" stroke-dasharray="70 {TRACK_X1 - TRACK_X0 - 70}"><animate attributeName="stroke-dashoffset" from="70" to="{-(TRACK_X1 - TRACK_X0 - 70)}" dur="4s" repeatCount="indefinite"/></line>
<line x1="{TRACK_X0}" y1="{TRACK_Y}" x2="{TRACK_X1}" y2="{TRACK_Y}" stroke="#ff9a2a" stroke-width="3" stroke-linecap="round" stroke-dasharray="70 {TRACK_X1 - TRACK_X0 - 70}"><animate attributeName="stroke-dashoffset" from="70" to="{-(TRACK_X1 - TRACK_X0 - 70)}" dur="4s" repeatCount="indefinite"/></line>
{''.join(nodes)}
<circle cx="1180" cy="84" r="4" fill="#3ecf8e"><animate attributeName="opacity" values="1;.25;1" dur="2s" repeatCount="indefinite"/></circle>
<text x="1168" y="88" font-size="12" fill="#8b98b3" font-weight="700" text-anchor="end" font-family="{MONO}" letter-spacing="2">PLE-BENCH HARNESS</text>
</svg>
'''
    OUT.write_text(svg, encoding="utf-8")
    print(f"wrote {OUT} ({len(svg)} bytes, belt copy {copy_w}px, loop {dur}s)")


if __name__ == "__main__":
    main()

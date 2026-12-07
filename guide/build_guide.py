#!/usr/bin/env python3
"""Build guide/index.html — the visual Gold Entry Playbook.

All diagrams are hand-built SVG generated with computed coordinates so the
candles, profile bins and level lines line up exactly. Run:

    python3 guide/build_guide.py

Output is a single self-contained HTML file (no CDN, no external assets).
"""
from __future__ import annotations

import math
from pathlib import Path

OUT = Path(__file__).resolve().parent / "index.html"

# =====================================================================
# shared bits
# =====================================================================

GOLD, GOLD2, CYAN = "#f0b429", "#ffd54f", "#4dd0e1"
UP, DOWN, MUTED, TEXT = "#3ddc84", "#ff5c7a", "#9a917f", "#eae5da"


def _arrow(x1, y1, x2, y2, color, w=3.0):
    ang = math.atan2(y2 - y1, x2 - x1)
    h = 9
    p1 = (x2 - h * math.cos(ang - 0.42), y2 - h * math.sin(ang - 0.42))
    p2 = (x2 - h * math.cos(ang + 0.42), y2 - h * math.sin(ang + 0.42))
    return (f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{color}" stroke-width="{w}" stroke-linecap="round"/>'
            f'<polygon points="{x2:.1f},{y2:.1f} {p1[0]:.1f},{p1[1]:.1f} '
            f'{p2[0]:.1f},{p2[1]:.1f}" fill="{color}"/>')


def _candles(spec, x0=0, pitch=20, width=11, Y=None, scale=1.0):
    """spec: [(o,h,l,c), ...] -> svg strings. Y maps price->y."""
    out = []
    for i, (o, h, l, c) in enumerate(spec):
        x = x0 + i * pitch
        col = UP if c >= o else DOWN
        top, bot = Y(max(o, c)), Y(min(o, c))
        out.append(
            f'<line x1="{x}" y1="{Y(h):.1f}" x2="{x}" y2="{Y(l):.1f}" '
            f'stroke="{col}" stroke-width="1.6"/>'
            f'<rect x="{x - width / 2:.1f}" y="{top:.1f}" width="{width}" '
            f'height="{max(1.6, bot - top):.1f}" fill="{col}" rx="1"/>')
    return "".join(out)


def _vbars(vals, x0, base, pitch=13, w=8, hi_color=None, hi_at=None):
    out = []
    for i, v in enumerate(vals):
        col = hi_color if (hi_at is not None and i == hi_at) else \
            "rgba(154,145,127,.55)"
        out.append(f'<rect x="{x0 + i * pitch}" y="{base - v:.0f}" width="{w}" '
                   f'height="{v:.0f}" rx="1.5" fill="{col}"/>')
    return "".join(out)


# =====================================================================
# 1. flow: how we get gold without MT5
# =====================================================================

def flow_svg() -> str:
    def box(x, y, w, h, label, sub="", accent=GOLD, dash=""):
        return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" '
                f'fill="rgba(240,180,41,.05)" stroke="{accent}" '
                f'stroke-width="1.4" {dash}/>'
                f'<text x="{x + w / 2}" y="{y + (26 if sub else h / 2 + 4)}" '
                f'text-anchor="middle" fill="{TEXT}" font-size="13" '
                f'font-weight="650">{label}</text>'
                + (f'<text x="{x + w / 2}" y="{y + 46}" text-anchor="middle" '
                   f'fill="{MUTED}" font-size="11">{sub}</text>' if sub else ""))

    def arrow(x1, y1, x2, y2, label=""):
        s = _arrow(x1, y1, x2, y2, "rgba(240,180,41,.75)", 2.2)
        if label:
            s += (f'<text x="{(x1 + x2) / 2}" y="{(y1 + y2) / 2 - 7}" '
                  f'text-anchor="middle" fill="{MUTED}" font-size="10.5">'
                  f'{label}</text>')
        return s

    parts = [
        box(8, 8, 196, 42, "Yahoo Finance", "", GOLD, ""),
        box(8, 66, 196, 42, "Stooq", "", GOLD, ""),
        box(8, 124, 196, 42, "any OHLCV CSV", "", "rgba(154,145,127,.7)", ""),
        # labels inside boxes (second line)
        f'<text x="106" y="34" text-anchor="middle" fill="{MUTED}" '
        f'font-size="10.5">GC=F · XAUUSD=X · no key</text>',
        f'<text x="106" y="92" text-anchor="middle" fill="{MUTED}" '
        f'font-size="10.5">xauusd m5/m15/h1 · no key</text>',
        f'<text x="106" y="150" text-anchor="middle" fill="{MUTED}" '
        f'font-size="10.5">drop it in data/</text>',
        arrow(206, 29, 262, 78), arrow(206, 87, 262, 87),
        arrow(206, 145, 262, 96),
        box(266, 56, 168, 62, "sources.sync()", "normalise → canonical CSV"),
        arrow(436, 87, 486, 87),
        box(490, 56, 158, 62, "data/GOLD_M5.csv", "time · OHLC · volume"),
        arrow(650, 78, 706, 44), arrow(650, 96, 706, 130),
        box(710, 16, 180, 54, "entry engine", "volume-first signals"),
        box(710, 106, 180, 54, "paper desk", "dummy trading · replay"),
        f'<text x="800" y="176" text-anchor="middle" fill="{MUTED}" '
        f'font-size="10.5">every consumer reads the same format — '
        f'swap the source, keep the system</text>',
    ]
    return (f'<svg viewBox="0 0 900 190" xmlns="http://www.w3.org/2000/svg" '
            f'role="img" aria-label="data flow">'
            + "".join(parts) + "</svg>")


# =====================================================================
# 2. anatomy of volume — the showpiece
# =====================================================================

def anatomy_svg() -> str:
    W, H = 940, 440
    Y = lambda p: 402 - (p - 4000) * 17.4     # 4000→402 · 4020→64

    candles = [
        (4001.0, 4002.5, 4000.2, 4001.8),
        (4001.8, 4003.0, 4001.0, 4002.6),
        (4002.6, 4003.2, 4001.4, 4001.9),
        (4001.9, 4004.0, 4001.5, 4003.7),
        (4003.7, 4004.4, 4002.8, 4003.2),
        (4003.2, 4006.8, 4003.0, 4006.2),
        (4006.2, 4007.5, 4005.6, 4007.1),
        (4007.1, 4007.8, 4005.9, 4006.3),
        (4006.3, 4008.6, 4006.0, 4008.2),
        (4008.2, 4008.9, 4006.8, 4007.2),
        (4007.2, 4007.9, 4005.4, 4005.8),
        (4005.8, 4006.4, 4004.6, 4006.0),
    ]

    # price bin -> relative volume (0..400 px)
    bins = {
        4000: 30, 4001: 55, 4002: 90, 4003: 150, 4004: 240, 4005: 330,
        4006: 400, 4007: 350, 4008: 300, 4009: 210, 4010: 130, 4011: 60,
        4012: 45, 4013: 80, 4014: 140, 4015: 200, 4016: 260, 4017: 180,
        4018: 110, 4019: 60, 4020: 35,
    }
    x0, maxw = 372, 400
    poc, vah, val = 4006.5, 4009.5, 4002.5

    p = [
        f'<rect x="0" y="0" width="{W}" height="{H}" rx="14" fill="#14120e"/>',
        # headers
        f'<text x="26" y="30" fill="{MUTED}" font-size="11.5" '
        f'letter-spacing="2">M5 CANDLES</text>',
        f'<text x="{x0}" y="30" fill="{MUTED}" font-size="11.5" '
        f'letter-spacing="2">VOLUME PROFILE →</text>',
        # value-area shading across the profile
        f'<rect x="{x0 - 14}" y="{Y(vah):.1f}" width="{maxw + 26}" '
        f'height="{Y(val) - Y(vah):.1f}" fill="rgba(240,180,41,.10)"/>',
        # profile bars
    ]
    for price, v in sorted(bins.items()):
        centre = price + 0.5
        is_poc = price == 4006
        col = GOLD if is_poc else "rgba(240,180,41,.42)"
        p.append(f'<rect x="{x0}" y="{Y(centre) - 7.6:.1f}" '
                 f'width="{v * maxw / 400:.0f}" height="15.2" rx="2" '
                 f'fill="{col}"'
                 + (' filter="url(#glow)"' if is_poc else '') + '/>')
    # candles
    p.append(_candles(candles, x0=92, pitch=21, width=12, Y=Y))
    # level lines + right-hand labels
    for price, label, col, dash in [
        (vah, f"VAH {vah:.2f}", "rgba(240,180,41,.85)", "6 5"),
        (poc, f"POC {poc:.2f}", GOLD, ""),
        (val, f"VAL {val:.2f}", "rgba(240,180,41,.85)", "6 5"),
    ]:
        y = Y(price)
        p.append(f'<line x1="26" y1="{y:.1f}" x2="{x0 + maxw + 10}" '
                 f'y2="{y:.1f}" stroke="{col}" stroke-width="1.3" '
                 + (f'stroke-dasharray="{dash}"' if dash else '') + '/>')
        p.append(f'<text x="{x0 + maxw + 18}" y="{y + 4:.1f}" fill="{col}" '
                 f'font-size="12" font-weight="650">{label}</text>')
    # HVN / LVN brackets on the far right
    def bracket(y1, y2, label, col):
        x = 884
        return (f'<path d="M{x},{y1:.0f} h-7 V{y2:.0f} h7" fill="none" '
                f'stroke="{col}" stroke-width="1.4"/>'
                f'<text x="{x + 6}" y="{(y1 + y2) / 2 + 4:.0f}" fill="{col}" '
                f'font-size="11.5" font-weight="650">{label}</text>')

    p.append(bracket(Y(4012.6), Y(4010.4), "LVN", CYAN))
    p.append(bracket(Y(4016.8), Y(4015.2), "HVN", "#c792ea"))
    # legend chips
    p.append(f'<text x="26" y="{H - 14}" fill="{MUTED}" font-size="11.5">'
             f'POC = fairest price · VA/VAH/VAL = 70% of volume · '
             f'HVN = acceptance (chop, targets) · LVN = rejection '
             f'(fast travel)</text>')
    return (f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
            f'role="img" aria-label="volume profile anatomy">'
            f'<defs><filter id="glow" x="-40%" y="-90%" width="180%" '
            f'height="280%"><feGaussianBlur stdDeviation="3.4" '
            f'result="b"/><feMerge><feMergeNode in="b"/>'
            f'<feMergeNode in="SourceGraphic"/></feMerge></filter></defs>'
            + "".join(p) + "</svg>")


# =====================================================================
# 3. the five setups — mini diagrams
# =====================================================================

def _frame(inner: str, title: str) -> str:
    return (f'<svg viewBox="0 0 340 178" xmlns="http://www.w3.org/2000/svg" '
            f'role="img" aria-label="{title}">' + inner +
            f'<text x="10" y="172" fill="{MUTED}" font-size="10.5">'
            f'M5 · entry at the close of the trigger bar</text></svg>')


def diagram_vwap() -> str:
    vwap = "M8,82 C60,76 100,88 150,82 S260,78 332,84"
    price = ("M8,58 L40,66 L72,94 L104,106 L136,99 L168,88 "
             "L200,72 L232,66 L264,54 L296,46 L330,36")
    return _frame(
        f'<path d="{price}" fill="none" stroke="{TEXT}" stroke-width="2.2" '
        f'stroke-linejoin="round"/>'
        f'<path d="{vwap}" fill="none" stroke="{CYAN}" stroke-width="2" '
        f'stroke-dasharray="6 5"/>'
        f'<text x="300" y="97" fill="{CYAN}" font-size="11.5" '
        f'font-weight="650">VWAP</text>'
        + _arrow(178, 104, 214, 66, UP)
        + f'<circle cx="174" cy="88" r="7" fill="none" stroke="{GOLD2}" '
          f'stroke-width="1.8"/>'
        f'<text x="162" y="130" fill="{GOLD2}" font-size="11.5" '
        f'font-weight="650">reclaim · rvol ≥ 1.15</text>'
        + _vbars([12, 11, 16, 14, 12, 15, 19, 42, 17, 15, 13], 14, 164,
                 hi_color=UP, hi_at=7),
        "VWAP reclaim")


def diagram_poc() -> str:
    price = ("M8,146 L44,134 L80,124 L116,110 L152,98 L188,84 "
             "L224,76 L260,62 L296,54 L332,42")
    return _frame(
        f'<line x1="8" y1="98" x2="332" y2="98" stroke="{GOLD}" '
        f'stroke-width="1.8" stroke-dasharray="7 5"/>'
        f'<text x="12" y="92" fill="{GOLD}" font-size="11.5" '
        f'font-weight="650">POC</text>'
        f'<path d="{price}" fill="none" stroke="{TEXT}" stroke-width="2.2" '
        f'stroke-linejoin="round"/>'
        f'<circle cx="152" cy="98" r="5.5" fill="{GOLD2}"/>'
        + _arrow(160, 96, 206, 66, UP)
        + f'<line x1="8" y1="124" x2="332" y2="124" stroke="{DOWN}" '
          f'stroke-width="1.6" stroke-dasharray="5 4"/>'
          f'<text x="182" y="137" fill="{DOWN}" font-size="11">SL below the '
          f'sweep</text>'
          f'<text x="228" y="34" fill="{UP}" font-size="11.5" '
          f'font-weight="650">T1 = 1.5R</text>'
          + _vbars([12, 13, 12, 14, 13, 12, 15, 34, 20, 16, 14], 14, 164,
                   hi_color=GOLD, hi_at=7),
        "POC pullback")


def diagram_breakout() -> str:
    price = ("M8,116 L44,106 L80,118 L116,102 L152,112 L188,104 "
             "L224,96 L260,86 L296,58 L332,40")
    return _frame(
        f'<rect x="8" y="88" width="324" height="40" fill="rgba(240,180,41,'
        f'.10)"/>'
        f'<line x1="8" y1="88" x2="332" y2="88" stroke="rgba(240,180,41,.85)" '
        f'stroke-width="1.5" stroke-dasharray="6 5"/>'
        f'<line x1="8" y1="128" x2="332" y2="128" stroke="rgba(240,180,41,'
        f'.85)" stroke-width="1.5" stroke-dasharray="6 5"/>'
        f'<text x="12" y="84" fill="{GOLD2}" font-size="11.5" '
        f'font-weight="650">VAH</text>'
        f'<text x="12" y="141" fill="{GOLD2}" font-size="11">VAL</text>'
        f'<text x="240" y="30" fill="{CYAN}" font-size="11.5" '
        f'font-weight="650">LVN — air</text>'
        f'<path d="{price}" fill="none" stroke="{TEXT}" stroke-width="2.2" '
        f'stroke-linejoin="round"/>'
        + _arrow(276, 80, 320, 44, UP)
        + f'<text x="14" y="150" fill="{GOLD2}" font-size="11.5" '
          f'font-weight="650">close beyond VAH · rvol ≥ 1.25</text>'
          + _vbars([13, 12, 15, 13, 14, 13, 16, 18, 26, 40, 44], 190, 164,
                   hi_color=UP, hi_at=10),
        "value breakout")


def diagram_climax() -> str:
    price = ("M8,48 L46,60 L84,72 L122,86 L160,100 L198,118")
    after = "M236,112 L272,92 L306,76 L332,64"
    return _frame(
        f'<path d="{price}" fill="none" stroke="{TEXT}" stroke-width="2.2" '
        f'stroke-linejoin="round"/>'
        f'<path d="{after}" fill="none" stroke="{TEXT}" stroke-width="2.2" '
        f'stroke-linejoin="round"/>'
        # climax candle: long lower wick, close in the upper half
        f'<line x1="217" y1="106" x2="217" y2="152" stroke="{DOWN}" '
        f'stroke-width="1.8"/>'
        f'<rect x="211" y="106" width="12" height="18" fill="{DOWN}" '
        f'rx="1"/>'
        + _arrow(228, 140, 268, 96, UP)
        + f'<text x="200" y="160" fill="{DOWN}" font-size="11.5" '
          f'font-weight="650">2.4× volume climax</text>'
          f'<text x="16" y="40" fill="{MUTED}" font-size="11">20-bar low · '
          f'close in upper half</text>'
          + _vbars([14, 13, 15, 14, 16, 15, 17, 16, 18, 17, 46, 20, 17], 30,
                   164, hi_color=DOWN, hi_at=10),
        "volume climax reversal")


def diagram_reversion() -> str:
    price = ("M8,104 L46,99 L84,94 L122,86 L160,70 L198,44 L232,34 "
             "L266,54 L300,76 L332,96")
    return _frame(
        f'<rect x="8" y="72" width="324" height="44" fill="rgba(240,180,41,'
        f'.10)"/>'
        f'<line x1="8" y1="72" x2="332" y2="72" stroke="rgba(240,180,41,.85)" '
        f'stroke-width="1.5" stroke-dasharray="6 5"/>'
        f'<line x1="8" y1="116" x2="332" y2="116" stroke="rgba(240,180,41,'
        f'.85)" stroke-width="1.5" stroke-dasharray="6 5"/>'
        f'<line x1="8" y1="94" x2="332" y2="94" stroke="{GOLD}" '
        f'stroke-width="1.4" stroke-dasharray="2 4"/>'
        f'<text x="12" y="68" fill="{GOLD2}" font-size="11">VAH</text>'
        f'<text x="12" y="129" fill="{GOLD2}" font-size="11">VAL</text>'
        f'<text x="140" y="90" fill="{GOLD}" font-size="11">POC magnet</text>'
        f'<path d="{price}" fill="none" stroke="{TEXT}" stroke-width="2.2" '
        f'stroke-linejoin="round"/>'
        + _arrow(238, 40, 238, 88, DOWN)
        + f'<text x="176" y="26" fill="{DOWN}" font-size="11.5" '
          f'font-weight="650">stretch +1 ATR</text>'
          f'<text x="250" y="140" fill="{CYAN}" font-size="11.5" '
          f'font-weight="650">rvol 0.7× — no one</text>'
          f'<text x="250" y="154" fill="{CYAN}" font-size="11.5" '
          f'font-weight="650">is up here</text>'
          + _vbars([13, 14, 12, 13, 12, 14, 13, 12, 11, 12, 13], 14, 164,
                   hi_color=CYAN, hi_at=6),
        "value reversion")


SETUPS = [
    ("vwap_reclaim", "1 · VWAP reclaim", diagram_vwap,
     "The trend’s leash. Price dips under session VWAP, then closes back "
     "above it with volume.",
     "stop: below the reclaim bar · rvol ≥ 1.15 · bonus if also above VAH"),
    ("poc_pullback", "2 · POC pullback", diagram_poc,
     "Buy the dip exactly where the session did business: the bar tags the "
     "POC inside value and closes back up.",
     "stop: below the sweep/VAL · rvol ≥ 1.0 · only with the trend"),
    ("value_breakout", "3 · Value breakout (LVN drive)", diagram_breakout,
     "Acceptance beyond the value area on volume — then there is nothing "
     "but a low-volume node overhead.",
     "stop: back inside the break bar · rvol ≥ 1.25 · LVN = bonus"),
    ("climax_reversal", "4 · Volume climax reversal", diagram_climax,
     "When everyone has finished buying/selling, the turn is near: 2× volume "
     "at a 20-bar extreme with an opposing close.",
     "stop: beyond the extreme · rvol ≥ 2.0 · fade the crowd"),
    ("value_reversion", "5 · Value reversion", diagram_reversion,
     "Price stretched more than 1 ATR beyond value on fading volume — "
     "no conviction up there, fade it back to the POC.",
     "stop: beyond the stretch · rvol < 0.9 · rejection close required"),
]


# =====================================================================
# 4. volume toolkit pieces
# =====================================================================

def rvol_gauge() -> str:
    """Semicircular gauge, needle at 1.8×."""
    cx, cy, r = 130, 126, 96
    def pt(angle_deg, rad):
        a = math.radians(angle_deg)
        return cx + rad * math.cos(a), cy - rad * math.sin(a)

    def arc(a0, a1, color, w):
        x0, y0 = pt(a0, r)
        x1, y1 = pt(a1, r)
        large = 1 if a1 - a0 > 180 else 0
        return (f'<path d="M{x0:.1f},{y0:.1f} A{r},{r} 0 {large} 0 '
                f'{x1:.1f},{y1:.1f}" fill="none" stroke="{color}" '
                f'stroke-width="{w}" stroke-linecap="round"/>')

    val = 1.8
    needle_a = 180 - (val / 3.0) * 180
    nx, ny = pt(needle_a, r - 14)
    tx, ty = pt(needle_a, r + 10)
    return (f'<svg viewBox="0 0 260 150" xmlns="http://www.w3.org/2000/svg" '
            f'role="img" aria-label="relative volume gauge">'
            + arc(180, 120, "rgba(154,145,127,.5)", 13)
            + arc(120, 60, GOLD, 13)
            + arc(60, 0, DOWN, 13)
            + f'<line x1="{cx}" y1="{cy}" x2="{nx:.1f}" y2="{ny:.1f}" '
              f'stroke="{TEXT}" stroke-width="2.6" stroke-linecap="round"/>'
              f'<circle cx="{cx}" cy="{cy}" r="6" fill="{GOLD2}"/>'
              f'<text x="{tx:.1f}" y="{ty:.1f}" text-anchor="middle" '
              f'fill="{GOLD2}" font-size="14" font-weight="750">1.8×</text>'
              f'<text x="{cx - r}" y="146" fill="{MUTED}" font-size="11">0</text>'
              f'<text x="{cx - r / 2 - 4:.0f}" y="46" fill="{MUTED}" '
              f'font-size="11">1×</text>'
              f'<text x="{cx + r / 2 - 6:.0f}" y="46" fill="{MUTED}" '
              f'font-size="11">2×</text>'
              f'<text x="{cx + r - 8}" y="146" fill="{MUTED}" '
              f'font-size="11">3×</text>'
              f'<text x="{cx}" y="102" text-anchor="middle" fill="{MUTED}" '
              f'font-size="10.5" letter-spacing="1.5">RELATIVE VOLUME</text>'
              f'</svg>')


def accept_reject() -> str:
    """Two mini panels: acceptance vs rejection of a level."""
    def panel(x, ok, label, sub):
        col = UP if ok else DOWN
        path = ("M0,74 L26,66 L52,44 L78,30" if ok else
                "M0,30 L26,38 L52,58 L78,74")
        return (f'<g transform="translate({x},0)">'
                f'<rect x="0" y="0" width="150" height="118" rx="10" '
                f'fill="rgba(255,255,255,.03)" stroke="rgba(255,255,255,.08)"/>'
                f'<line x1="12" y1="58" x2="138" y2="58" stroke="{GOLD}" '
                f'stroke-width="1.4" stroke-dasharray="5 4"/>'
                f'<text x="16" y="52" fill="{GOLD2}" font-size="9.5">level</text>'
                f'<path d="{path}" transform="translate(20,8)" fill="none" '
                f'stroke="{col}" stroke-width="2.4" stroke-linejoin="round"/>'
                + _arrow(112 if ok else 96, 34 if ok else 74,
                         132, 14 if ok else 96, col, 2.4)
                + f'<text x="12" y="134" fill="{col}" font-size="12" '
                  f'font-weight="650">{label}</text>'
                  f'<text x="12" y="150" fill="{MUTED}" font-size="10.5">'
                  f'{sub}</text></g>')

    return (f'<svg viewBox="0 0 320 160" xmlns="http://www.w3.org/2000/svg" '
            f'role="img" aria-label="acceptance vs rejection">'
            + panel(0, True, "ACCEPTANCE", "close beyond · volume in")
            + panel(170, False, "REJECTION", "wick through · close back")
            + "</svg>")


def risk_svg() -> str:
    """R-multiple anatomy: 1R risk, 1.5R partial, 2.5R runner."""
    x_entry, x_stop, x_t1, x_t2 = 210, 60, 435, 585
    y, h = 44, 30
    return (f'<svg viewBox="0 0 660 128" xmlns="http://www.w3.org/2000/svg" '
            f'role="img" aria-label="risk reward model">'
            f'<rect x="{x_stop}" y="{y}" width="{x_entry - x_stop}" '
            f'height="{h}" rx="6" fill="rgba(255,92,122,.35)" '
            f'stroke="{DOWN}" stroke-width="1.4"/>'
            f'<rect x="{x_entry}" y="{y}" width="{x_t1 - x_entry}" '
            f'height="{h}" rx="6" fill="rgba(61,220,132,.30)" '
            f'stroke="{UP}" stroke-width="1.4"/>'
            f'<rect x="{x_t1}" y="{y}" width="{x_t2 - x_t1}" height="{h}" '
            f'rx="6" fill="rgba(61,220,132,.16)" stroke="{UP}" '
            f'stroke-width="1.4"/>'
            f'<text x="{(x_stop + x_entry) / 2}" y="{y + 20}" '
            f'text-anchor="middle" fill="{DOWN}" font-size="13" '
            f'font-weight="700">1R risk</text>'
            f'<text x="{(x_entry + x_t1) / 2}" y="{y + 20}" '
            f'text-anchor="middle" fill="{UP}" font-size="13" '
            f'font-weight="700">+1.5R · close half</text>'
            f'<text x="{(x_t1 + x_t2) / 2}" y="{y + 20}" '
            f'text-anchor="middle" fill="{UP}" font-size="13" '
            f'font-weight="700">+1R more · runner</text>'
            + "".join(
                f'<line x1="{x}" y1="{y + h}" x2="{x}" y2="{y + h + 8}" '
                f'stroke="{MUTED}"/>'
                f'<text x="{x}" y="{y + h + 24}" text-anchor="middle" '
                f'fill="{lab_col}" font-size="12.5" font-weight="650">'
                f'{lab}</text>'
                for x, lab, lab_col in [
                    (x_stop, "stop", DOWN), (x_entry, "entry", GOLD2),
                    (x_t1, "T1", UP), (x_t2, "T2", UP)])
            + f'<text x="{(x_stop + x_entry) / 2}" y="{y - 10}" '
              f'text-anchor="middle" fill="{MUTED}" font-size="11.5">'
              f'structure: sweep low / VWAP / value edge</text>'
              f'<text x="{x_entry}" y="106" fill="{MUTED}" font-size="11.5">'
              f'breakeven stop after T1 — the runner can never lose</text>'
              f'</svg>')


# =====================================================================
# page
# =====================================================================

CSS = """
  :root{--bg:#0c0b09;--panel:#151310;--panel2:#1a1713;--line:#2a2620;
    --gold:#f0b429;--gold2:#ffd54f;--cyan:#4dd0e1;--up:#3ddc84;
    --down:#ff5c7a;--text:#eae5da;--muted:#9a917f}
  *{box-sizing:border-box}
  html{scroll-behavior:smooth}
  body{margin:0;background:var(--bg);color:var(--text);
    font:16px/1.65 system-ui,-apple-system,"Segoe UI",sans-serif;
    background-image:
      radial-gradient(1100px 600px at 80% -10%,rgba(240,180,41,.08),transparent 60%),
      radial-gradient(900px 500px at -10% 40%,rgba(77,208,225,.05),transparent 60%);}
  .wrap{max-width:1060px;margin:0 auto;padding:0 22px}
  header.hero{padding:96px 0 64px;position:relative;overflow:hidden}
  .kicker{letter-spacing:.3em;font-size:12px;color:var(--gold);
    text-transform:uppercase;font-weight:700}
  h1{font-size:clamp(40px,7vw,74px);line-height:1.04;margin:14px 0 18px;
    font-weight:800;letter-spacing:-.02em;
    background:linear-gradient(100deg,#fff 10%,var(--gold2) 45%,var(--gold) 70%,#b87a12);
    -webkit-background-clip:text;background-clip:text;color:transparent;}
  .lede{font-size:19px;color:var(--muted);max-width:640px}
  .chips{display:flex;gap:10px;flex-wrap:wrap;margin-top:26px}
  .chip{border:1px solid var(--line);border-radius:99px;padding:6px 14px;
    font-size:13px;color:var(--muted);background:rgba(255,255,255,.02)}
  .chip b{color:var(--gold2);font-weight:650}
  section{padding:54px 0 10px}
  h2{font-size:clamp(26px,3.6vw,38px);letter-spacing:-.01em;margin:0 0 8px;
    display:flex;gap:14px;align-items:baseline}
  h2 .no{color:var(--gold);font-size:.55em;font-weight:800;
    letter-spacing:.18em;border:1px solid rgba(240,180,41,.4);
    padding:4px 10px;border-radius:8px;background:rgba(240,180,41,.07)}
  .sub{color:var(--muted);max-width:760px;margin:0 0 26px}
  .card{background:linear-gradient(180deg,var(--panel2),var(--panel));
    border:1px solid var(--line);border-radius:16px;padding:22px;
    box-shadow:0 14px 40px rgba(0,0,0,.35)}
  .grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
  .grid5{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));
    gap:16px}
  .src h3{margin:0 0 6px;font-size:17px}
  .src p{margin:0 0 12px;color:var(--muted);font-size:14px}
  code,pre{font-family:ui-monospace,Menlo,Consolas,monospace}
  code{background:rgba(240,180,41,.1);border:1px solid rgba(240,180,41,.25);
    color:var(--gold2);padding:1px 7px;border-radius:6px;font-size:.86em}
  pre{background:#100e0b;border:1px solid var(--line);border-radius:12px;
    padding:14px 16px;overflow:auto;font-size:13.5px;color:#cfc8ba;
    line-height:1.6;margin:14px 0 0}
  pre .g{color:var(--up)} pre .c{color:var(--muted)}
  .fig{margin:26px 0 8px}
  .fig svg{width:100%;height:auto;display:block}
  .cap{color:var(--muted);font-size:13.5px;text-align:center;margin-top:10px}
  .setup{display:flex;flex-direction:column;gap:12px}
  .setup .t{font-size:18px;font-weight:750;letter-spacing:.01em}
  .setup .t span{color:var(--gold)}
  .setup p{margin:0;color:var(--muted);font-size:14.5px}
  .rule{font-size:13.5px;border-left:3px solid var(--gold);
    padding:8px 12px;background:rgba(240,180,41,.06);border-radius:0 8px 8px 0}
  .rule b{color:var(--gold2)}
  .formula{font-size:20px;text-align:center;padding:18px;
    background:rgba(240,180,41,.07);border:1px dashed rgba(240,180,41,.45);
    border-radius:12px;margin:18px 0}
  .formula b{color:var(--gold2)}
  ol.check{counter-reset:c;list-style:none;padding:0;margin:18px 0 0}
  ol.check li{counter-increment:c;position:relative;padding:14px 18px 14px 64px;
    border:1px solid var(--line);border-radius:12px;margin-bottom:10px;
    background:rgba(255,255,255,.015)}
  ol.check li::before{content:counter(c);position:absolute;left:16px;top:50%;
    transform:translateY(-50%);width:32px;height:32px;border-radius:50%;
    display:grid;place-items:center;font-weight:800;color:#17130a;
    background:linear-gradient(160deg,var(--gold2),var(--gold))}
  ol.check b{color:var(--gold2)}
  ol.check span{color:var(--muted);font-size:14.5px;display:block;margin-top:2px}
  table.pts{width:100%;border-collapse:collapse;font-size:14.5px;margin-top:8px}
  table.pts td,table.pts th{padding:10px 12px;border-bottom:1px solid var(--line);
    text-align:left;vertical-align:top}
  table.pts th{color:var(--gold2);font-size:12px;letter-spacing:.12em;
    text-transform:uppercase}
  table.pts td:last-child{color:var(--muted)}
  .twocol{display:grid;grid-template-columns:1.05fr .95fr;gap:26px;
    align-items:center}
  ul.rules{margin:8px 0 0;padding-left:20px;color:var(--muted);font-size:15px}
  ul.rules li{margin:7px 0}
  ul.rules b{color:var(--text)}
  footer{margin-top:70px;padding:44px 0 70px;border-top:1px solid var(--line);
    color:var(--muted);font-size:14.5px}
  footer .cta{font-size:19px;color:var(--text);margin-bottom:14px}
  footer .cta b{color:var(--gold2)}
  @media(max-width:860px){
    .grid3,.grid2,.twocol{grid-template-columns:1fr}
    header.hero{padding-top:64px}
  }
"""


def build() -> str:
    setups_html = "".join(
        f'<div class="card setup">'
        f'<div class="t">{title.replace(" · ", " · <span>")}</span></div>'
        if False else
        f'<div class="card setup">'
        f'<div class="t">{_title_html(title)}</div>'
        f'<div class="fig" style="margin:0">{fn()}</div>'
        f'<p>{blurb}</p>'
        f'<div class="rule"><b>Rules —</b> {rules}</div>'
        f'</div>'
        for _, title, fn, blurb, rules in SETUPS)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>The Gold Entry Playbook — volume-first entries for XAUUSD</title>
<style>{CSS}</style>
</head>
<body>

<header class="hero"><div class="wrap">
  <div class="kicker">XAU/USD · M5 · volume-first</div>
  <h1>The Gold<br>Entry Playbook</h1>
  <p class="lede">Five repeatable trade entries for gold, each confirmed by
  volume — plus the exact risk model and routine that keeps them honest.
  Built to be practised on the paper desk before a cent is real.</p>
  <div class="chips">
    <span class="chip"><b>5</b>&nbsp;setups</span>
    <span class="chip"><b>volume</b>&nbsp;confirms · price decides</span>
    <span class="chip"><b>1R</b>&nbsp;risk → <b>1.5R</b> / <b>2.5R</b> exits</span>
    <span class="chip"><b>0</b>&nbsp;MT5 required</span>
  </div>
</div></header>

<main class="wrap">

<section id="connect">
  <h2><span class="no">00</span> Connect to gold — without MT5</h2>
  <p class="sub">The chart feed no longer depends on a terminal. Two free
  no-key sources normalise into one canonical CSV; anything else that speaks
  OHLCV drops straight in. The entry engine and the paper desk only ever
  read that one format.</p>
  <div class="fig">{flow_svg()}
    <div class="cap">one normaliser in, one format out — sources are
    interchangeable</div></div>
  <div class="grid3" style="margin-top:22px">
    <div class="card src">
      <h3>Yahoo Finance</h3>
      <p><code>GC=F</code> (COMEX futures) or <code>XAUUSD=X</code> (spot).
      5-minute bars for the last 5 days, 15m/1h further back. No key, no
      account.</p>
      <pre><span class="c"># 5m bars → data/GOLD_M5.csv</span>
python3 -m scalp_dash.sources \
  --source yahoo --interval 5m</pre>
    </div>
    <div class="card src">
      <h3>Stooq</h3>
      <p><code>xauusd</code> daily exports in m5/m15/h1/d1 resolution,
      plain CSV, no key. Handy for longer history than Yahoo’s intraday
      window.</p>
      <pre><span class="c"># last 30 days of m5</span>
python3 -m scalp_dash.sources \
  --source stooq --interval m5</pre>
    </div>
    <div class="card src">
      <h3>Any OHLCV CSV</h3>
      <p>Exported from a broker app, a spreadsheet, or a log you keep
      yourself. Columns <code>time,open,high,low,close,tick_volume</code>
      are all that’s required.</p>
      <pre><span class="c"># replay anything</span>
python3 -m paper_trading \
  --csv data/YOUR_FILE.csv</pre>
    </div>
  </div>
  <p class="sub" style="margin-top:18px">When you later want keyed or
  streaming feeds — OANDA practice (prices <i>and</i> fills, free), Twelve
  Data, Alpha Vantage — they slot into <code>scalp_dash/sources.py</code>
  behind the same normaliser. Nothing upstream of <code>data/</code>
  changes.</p>
</section>

<section id="anatomy">
  <h2><span class="no">01</span> Anatomy of volume</h2>
  <p class="sub">Every setup in this playbook is read against the same map:
  where volume actually traded. The profile turns “the price is high” into
  “the price is <i>stretched from value on no volume</i>” — which is a
  trade, not an opinion.</p>
  <div class="fig">{anatomy_svg()}
    <div class="cap">candles on the left, the same session’s volume
    distributed by price on the right</div></div>
  <div class="grid2" style="margin-top:20px">
    <div class="card">
      <h3 style="margin-top:0;color:var(--gold2)">What the map tells you</h3>
      <ul class="rules">
        <li><b>POC</b> — the fairest price of the session. Dips that tag it
        and recover are acceptance, not damage.</li>
        <li><b>VAH / VAL</b> — the edges of the 70% value area. Closes
        beyond them on volume are <b>breakouts</b>; closes beyond them on
        <i>fading</i> volume are <b>stretches</b>.</li>
        <li><b>HVN</b> — a shelf. Price churns here; it is also where
        targets like to sit.</li>
        <li><b>LVN</b> — a vacuum. Price moves through it fast; stops are
        safest on the <i>near</i> side of it.</li>
      </ul>
    </div>
    <div class="card">
      <h3 style="margin-top:0;color:var(--cyan)">How the desk computes it</h3>
      <ul class="rules">
        <li>Rolling <b>60-bar</b> window (5 h of M5) → POC, 70% value area,
        HVN/LVN detection — the same maths as the read-only dashboard.</li>
        <li><b>Session VWAP</b> reset per RTH/overnight session, volume
        weighted: (H+L+C)/3 × volume.</li>
        <li><b>Relative volume</b> = this bar ÷ mean of the previous 20 —
        the “is anyone actually here?” meter.</li>
        <li>Every signal needs <b>both</b> price location (structure) and
        volume confirmation. Neither alone is a setup.</li>
      </ul>
    </div>
  </div>
</section>

<section id="setups">
  <h2><span class="no">02</span> The five entries</h2>
  <p class="sub">Same skeleton every time: <b>location</b> (where in
  value/VWAP/structure) + <b>volume confirmation</b> + a stop placed where
  the idea is <i>wrong</i> — then 1.5R off half, 2.5R off the rest. Signals
  print on the close of the trigger bar; nothing is chased mid-bar.</p>
  <div class="grid5">{setups_html}</div>
</section>

<section id="volume">
  <h2><span class="no">03</span> Volume techniques that earn their keep</h2>
  <div class="twocol" style="margin-top:18px">
    <div class="card">
      <h3 style="margin-top:0;color:var(--gold2)">Relative volume first</h3>
      <p style="color:var(--muted);margin:6px 0 0;font-size:15px">
      Volume without context is noise. Divide this bar by the average of the
      previous 20 and the question answers itself: below 1× nobody is
      participating, 1.25×+ confirms a breakout, 2×+ at an extreme is a
      climax — the crowd’s last stand.</p>
      <div class="fig" style="max-width:300px;margin:10px auto 0">
        {rvol_gauge()}</div>
    </div>
    <div class="card">
      <h3 style="margin-top:0;color:var(--gold2)">Acceptance vs rejection</h3>
      <p style="color:var(--muted);margin:6px 0 4px;font-size:15px">
      A wick through a level means nothing until the bar <i>closes</i> on
      the far side with volume behind it.</p>
      <div class="fig" style="margin:6px auto 0">{accept_reject()}</div>
    </div>
  </div>
  <div class="card" style="margin-top:16px">
    <h3 style="margin-top:0;color:var(--gold2)">The three volume moves</h3>
    <table class="pts">
      <tr><th>Technique</th><th>Read</th><th>Used by</th></tr>
      <tr><td><b>Stacking</b> — successive bars above 1.25× in one
      direction</td><td>participation is building, not a one-bar spike</td>
      <td>value breakout · VWAP reclaim</td></tr>
      <tr><td><b>Climax</b> — ≥2× volume at a 20-bar extreme with an
      opposing close</td><td>the last of the crowd is consumed</td>
      <td>climax reversal</td></tr>
      <tr><td><b>Fade</b> — price extending while volume shrinks below
      0.9×</td><td>no conviction behind the move</td>
      <td>value reversion</td></tr>
    </table>
  </div>
</section>

<section id="risk">
  <h2><span class="no">04</span> Risk: the only thing you control</h2>
  <p class="sub">Entries are interchangeable; survival is not. Size from
  the stop — never the other way round — and let the R-multiple do the
  talking.</p>
  <div class="fig">{risk_svg()}</div>
  <div class="formula">
    <b>ounces</b> = (balance × risk%) ÷ stop distance in $
    &nbsp;&nbsp;→&nbsp;&nbsp; $10,000 × 1% ÷ $5.00 stop =
    <b>20 oz</b>
  </div>
  <div class="grid3">
    <div class="card"><b style="color:var(--gold2)">0.5–1% per idea</b>
      <p style="color:var(--muted);font-size:14.5px;margin-bottom:0">Default
      1%. Drop to 0.5% while learning a setup, or after two consecutive
      losses.</p></div>
    <div class="card"><b style="color:var(--gold2)">Stops are structural</b>
      <p style="color:var(--muted);font-size:14.5px;margin-bottom:0">Beyond
      the sweep, the VWAP, the value edge — never a dollar amount you
      “feel”. If it is hit, the idea was wrong.</p></div>
    <div class="card"><b style="color:var(--gold2)">Halve at 1.5R</b>
      <p style="color:var(--muted);font-size:14.5px;margin-bottom:0">Take
      half, move the stop to breakeven: the runner can then only break
      even. Three losses in a row → stand down, review the tape.</p></div>
  </div>
</section>

<section id="routine">
  <h2><span class="no">05</span> The routine</h2>
  <p class="sub">Same five questions on every bar you are considering.
  If one answer is missing, there is no trade.</p>
  <ol class="check">
    <li><b>Locate.</b> Where is price relative to value and VWAP?
      <span>Above VAH, below VAL, inside value, or stretched? This picks
      which of the five setups is even eligible.</span></li>
    <li><b>Confirm with volume.</b> Is rvol ≥ 1.25 for a breakout, ≥ 1.15
      for a reclaim, ≥ 2.0 for a climax, &lt; 0.9 for a fade?
      <span>No volume, no entry — the close alone is not evidence.</span></li>
    <li><b>Check the road ahead.</b> What sits between here and the
      target — an HVN (slow, take the partial early) or an LVN (fast, let
      it run)? <span>The profile decides how greedy you are allowed to
      be.</span></li>
    <li><b>Pre-commit the exit.</b> Entry, stop, T1 and T2 typed in before
      the order exists. Risk ≤ 1%. <span>If the numbers do not reach 1R
      to T1, skip it — there will be another bar.</span></li>
    <li><b>Journal on the paper desk.</b> Twenty takes of a setup before
      it goes anywhere near real money. <span>Blotter, R, and how it
      closed — the desk records all three.</span></li>
  </ol>
</section>

</main>

<footer><div class="wrap">
  <div class="cta">Read it once. <b>Practise it on the paper desk.</b>
  Nothing here touches a live order.</div>
  <pre>python3 -m paper_trading --port 8080     <span class="c"># dummy trading desk</span>
python3 -m scalp_dash   --port 8081      <span class="c"># read-only levels dashboard</span>
python3 -m scalp_dash.sources --source yahoo --interval 5m   <span class="c"># refresh data</span></pre>
  <p style="margin-top:18px;font-size:13px">The desk replays
  <code>data/GOLD_M5.csv</code> bar by bar with spread and slippage,
  scores every fill in R, and takes the same signals the engine prints —
  so the numbers you get here are the numbers you would get there.</p>
</div></footer>

</body>
</html>
"""


def _title_html(title: str) -> str:
    if " · " in title:
        a, b = title.split(" · ", 1)
        return f'{a} · <span>{b}</span>'
    return title


if __name__ == "__main__":
    OUT.write_text(build())
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")

"""CheerApp logo, on the RefereeX family base (dark disc, red->yellow->green ring, white art,
bold word mark, icon row - like RefereeX and ClassX). Original artwork, all shapes drawn here.

    python3 branding/make_logo.py      # writes cheerapp-logo.svg / cheerapp-icon.svg (+ PNGs via rsvg-convert)
"""
import math
import pathlib
import subprocess

OUT = pathlib.Path(__file__).parent
BG = "#22252A"
RING = [("0", "#E8412B"), ("0.35", "#F28C1E"), ("0.7", "#F6C21C"), ("1", "#6CC24A")]
CROWD = ["#E8412B", "#F28C1E", "#F6C21C", "#6CC24A"]


def burst(cx, cy, r_out, r_in, n, rot=0.0):
    pts = []
    for i in range(n * 2):
        r = r_out if i % 2 == 0 else r_in
        a = rot + math.pi * i / n
        pts.append(f"{cx + r * math.cos(a):.1f},{cy + r * math.sin(a):.1f}")
    return "M" + " L".join(pts) + " Z"


def defs():
    stops = "".join(f'<stop offset="{o}" stop-color="{c}"/>' for o, c in RING)
    return f"""<defs>
  <linearGradient id="ring" x1="0" y1="1" x2="1" y2="0">{stops}</linearGradient>
  <linearGradient id="pom" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#F6C21C"/><stop offset="1" stop-color="#F28C1E"/></linearGradient>
  <linearGradient id="beam" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="#FFFFFF" stop-opacity="0.22"/><stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/></linearGradient>
  <radialGradient id="glow" cx="0.5" cy="0.42" r="0.5"><stop offset="0" stop-color="#FFFFFF" stop-opacity="0.10"/><stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/></radialGradient>
</defs>"""


def emblem(dx=0, dy=0, s=1.0):
    """Spotlights, the crowd of phone-pixels, and the jumping cheerleader."""
    g = []
    # stage spotlights from the lower corners, crossing behind the figure
    g.append('<path d="M190,690 L470,150 L560,170 Z" fill="url(#beam)"/>')
    g.append('<path d="M834,690 L554,150 L464,170 Z" fill="url(#beam)"/>')
    g.append('<circle cx="512" cy="360" r="300" fill="url(#glow)"/>')
    # crowd: three curved rows of glowing dots (every phone a pixel)
    k = 0
    for row, (y0, sag, n, r) in enumerate([(600, 34, 15, 11), (640, 40, 17, 12), (682, 46, 19, 13)]):
        for i in range(n):
            t = i / (n - 1)
            x = 512 + (t - 0.5) * (430 + row * 70)
            y = y0 + sag * (1 - (2 * t - 1) ** 2)
            col = CROWD[int(t * 3.999)]
            g.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{col}" opacity="0.95"/>')
            k += 1
    # cheerleader: star jump, arms up in a V with pom-poms
    W = "#FFFFFF"
    limb = 'stroke="#FFFFFF" stroke-width="30" stroke-linecap="round" stroke-linejoin="round" fill="none"'
    g.append(f'<path d="M482,300 L432,240 L398,182" {limb}/>')           # left arm
    g.append(f'<path d="M542,300 L592,240 L626,182" {limb}/>')           # right arm
    g.append(f'<path d="{burst(384, 158, 64, 40, 14, 0.2)}" fill="url(#pom)"/>')
    g.append(f'<path d="{burst(640, 158, 64, 40, 14, 0.0)}" fill="url(#pom)"/>')
    g.append(f'<path d="M500,452 L462,512 L432,566" {limb}/>')           # left leg
    g.append(f'<path d="M524,452 L562,512 L592,566" {limb}/>')           # right leg
    g.append(f'<ellipse cx="420" cy="574" rx="26" ry="14" fill="{W}" transform="rotate(-20 420 574)"/>')
    g.append(f'<ellipse cx="604" cy="574" rx="26" ry="14" fill="{W}" transform="rotate(20 604 574)"/>')
    g.append(f'<path d="M470,290 Q512,276 554,290 L540,392 L484,392 Z" fill="{W}"/>')  # top
    g.append('<path d="M484,300 L512,338 L540,300" stroke="#E8412B" stroke-width="12" fill="none" stroke-linejoin="round"/>')  # V-neck stripe
    g.append('<path d="M482,388 L542,388 L590,462 L434,462 Z" fill="#E8412B"/>')  # skirt
    g.append('<path d="M482,388 L542,388 L551,402 L473,402 Z" fill="#F6C21C"/>')  # waistband
    for x0, x1 in ((496, 476), (512, 512), (528, 548)):
        g.append(f'<path d="M{x0},404 L{x1},460" stroke="#B82E1D" stroke-width="5"/>')  # pleats
    g.append(f'<rect x="500" y="254" width="24" height="30" rx="8" fill="{W}"/>')  # neck
    g.append(f'<circle cx="512" cy="226" r="42" fill="{W}"/>')                     # head
    g.append(f'<path d="M526,190 C548,150 590,146 586,176 C576,166 556,168 540,200 Z" fill="{W}"/>')  # high ponytail
    g.append('<path d="M522,186 L540,176 L542,196 Z" fill="#F28C1E"/>')            # hair bow
    return f'<g transform="translate({dx} {dy}) scale({s})">' + "".join(g) + "</g>"


def icons(y):
    """Sport (ball), show (theatre masks), opera/concert (music note)."""
    W = 'fill="none" stroke="#FFFFFF" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"'
    bx = 392
    ball = f'<circle cx="{bx}" cy="{y}" r="28" fill="#FFFFFF"/>'
    ball += f'<path d="{burst(bx, y, 11, 11, 5, -math.pi / 2)}" fill="{BG}"/>'
    for i in range(5):
        a = -math.pi / 2 + i * 2 * math.pi / 5
        ball += (f'<path d="M{bx + 11 * math.cos(a):.1f},{y + 11 * math.sin(a):.1f} '
                 f'L{bx + 21 * math.cos(a):.1f},{y + 21 * math.sin(a):.1f}" stroke="{BG}" stroke-width="4"/>')
        c = a + math.pi / 5
        ball += f'<circle cx="{bx + 25 * math.cos(c):.1f}" cy="{y + 25 * math.sin(c):.1f}" r="5.5" fill="{BG}"/>'
    m = 512
    masks = (f'<path d="M{m-34},{y-26} Q{m-12},{y-34} {m+6},{y-24} L{m+2},{y+6} Q{m-14},{y+32} {m-30},{y+4} Z" fill="#FFFFFF"/>'
             f'<path d="M{m-24},{y-10} l8,-3 M{m-6},{y-13} l8,2 M{m-24},{y+4} Q{m-14},{y+16} {m-4},{y+3}" stroke="{BG}" stroke-width="4" fill="none" stroke-linecap="round"/>'
             f'<path d="M{m+8},{y-18} Q{m+26},{y-24} {m+42},{y-14} L{m+38},{y+14} Q{m+24},{y+36} {m+10},{y+12} Z" {W}/>'
             f'<path d="M{m+16},{y-6} l7,2 M{m+30},{y-4} l7,-2 M{m+16},{y+18} Q{m+26},{y+8} {m+34},{y+16}" stroke="#FFFFFF" stroke-width="4" fill="none" stroke-linecap="round"/>')
    nx = 624
    note = (f'<ellipse cx="{nx}" cy="{y+18}" rx="14" ry="10" fill="#FFFFFF" transform="rotate(-20 {nx} {y+18})"/>'
            f'<ellipse cx="{nx+38}" cy="{y+10}" rx="14" ry="10" fill="#FFFFFF" transform="rotate(-20 {nx+38} {y+10})"/>'
            f'<path d="M{nx+12},{y+14} L{nx+12},{y-26} L{nx+50},{y-34} L{nx+50},{y+6}" {W}/>'
            f'<path d="M{nx+12},{y-14} L{nx+50},{y-22}" {W}/>')
    return ball + masks + note


def logo():
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
{defs()}
<circle cx="512" cy="512" r="494" fill="url(#ring)"/>
<circle cx="512" cy="512" r="462" fill="{BG}"/>
{emblem(dx=0, dy=-10)}
<text x="512" y="828" text-anchor="middle" font-family="Avenir Next, Helvetica Neue, Arial, sans-serif" font-weight="800" font-size="118" fill="#FFFFFF" letter-spacing="-1">CheerApp</text>
{icons(900)}
</svg>
"""


def icon():
    """App icon: full-bleed square (iOS/Android mask the corners), emblem only."""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
{defs()}
<rect width="1024" height="1024" fill="{BG}"/>
<circle cx="512" cy="512" r="440" fill="none" stroke="url(#ring)" stroke-width="30"/>
{emblem(dx=25.6, dy=120, s=0.95)}
</svg>
"""


def adaptive_foreground():
    """Android adaptive-icon foreground: transparent, art inside the 66/108 safe circle."""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
{defs()}
<circle cx="512" cy="512" r="300" fill="none" stroke="url(#ring)" stroke-width="20"/>
{emblem(dx=205, dy=265, s=0.6)}
</svg>
"""


for name, svg in (("cheerapp-logo", logo()), ("cheerapp-icon", icon()), ("cheerapp-android-foreground", adaptive_foreground())):
    (OUT / f"{name}.svg").write_text(svg)
    subprocess.run(["rsvg-convert", "-w", "1024", "-h", "1024", "-o", str(OUT / f"{name}.png"), str(OUT / f"{name}.svg")], check=True)
print("written:", *sorted(p.name for p in OUT.glob("cheerapp-*")))

"""Netatmo -> PNG dashboard -> album Google Fotek (fotorámeček Nest Hubu).

Použití:
  python hub.py --demo out.png      # vymyšlená data, jen vykreslí obrázek
  python hub.py --state state.json  # ostrý běh (GitHub Action)

Proměnné prostředí pro ostrý běh:
  NETATMO_CLIENT_ID, NETATMO_CLIENT_SECRET, NETATMO_REFRESH_TOKEN
  GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN
  HUB_SIZE (volitelně, výchozí 1024x600), GPHOTOS_ALBUM (volitelně, výchozí "Netatmo Hub")
"""

import argparse
import json
import math
import os
import random
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator  # noqa: E402
import requests  # noqa: E402

# DejaVu Sans je součástí matplotlibu, obrázek tak vypadá stejně lokálně i v Actions
plt.rcParams["font.family"] = "DejaVu Sans"

TZ = ZoneInfo("Europe/Prague")
NETATMO = "https://api.netatmo.com"
PHOTOS = "https://photoslibrary.googleapis.com/v1"

BG = "#101418"
FG = "#f2f4f6"
MUTED = "#8a96a3"
TEMP = "#ffb547"
RAIN = "#4aa3ff"


# --- Netatmo -----------------------------------------------------------------

def netatmo_token(state):
    """Vymění refresh token za access token. Netatmo refresh token rotuje,
    proto se nový ukládá do stavu (šifrovaná cache v Actions)."""
    refresh = state.get("netatmo_refresh_token") or os.environ["NETATMO_REFRESH_TOKEN"]
    r = requests.post(f"{NETATMO}/oauth2/token", data={
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": os.environ["NETATMO_CLIENT_ID"],
        "client_secret": os.environ["NETATMO_CLIENT_SECRET"],
    }, timeout=30)
    if r.status_code != 200 and state.get("netatmo_refresh_token"):
        # token z cache neplatí -> zkusit ten ze secretu (např. po ručním přegenerování)
        state.pop("netatmo_refresh_token")
        return netatmo_token(state)
    r.raise_for_status()
    data = r.json()
    state["netatmo_refresh_token"] = data["refresh_token"]
    return data["access_token"]


def measure(token, device_id, module_id, scale, mtype, begin):
    r = requests.get(f"{NETATMO}/api/getmeasure", headers={"Authorization": f"Bearer {token}"}, params={
        "device_id": device_id, "module_id": module_id, "scale": scale, "type": mtype,
        "date_begin": int(begin), "optimize": "false", "real_time": "true",
    }, timeout=30)
    r.raise_for_status()
    body = r.json().get("body") or {}
    return sorted((datetime.fromtimestamp(int(ts), TZ), v[0]) for ts, v in body.items() if v and v[0] is not None)


def fetch(state):
    token = netatmo_token(state)
    r = requests.get(f"{NETATMO}/api/getstationsdata", headers={"Authorization": f"Bearer {token}"}, timeout=30)
    r.raise_for_status()
    station = r.json()["body"]["devices"][0]
    outdoor = next((m for m in station.get("modules", []) if m["type"] == "NAModule1"), None)
    rain = next((m for m in station.get("modules", []) if m["type"] == "NAModule3"), None)
    begin = time.time() - 24 * 3600
    indoor = station.get("dashboard_data") or {}
    d = {
        "now": datetime.now(TZ),
        "indoor_temp": indoor.get("Temperature"),
        "co2": indoor.get("CO2"),
        "outdoor_temp": None, "outdoor_at": None, "temp_series": [], "rain_series": [],
    }
    if outdoor:
        dd = outdoor.get("dashboard_data") or {}
        d["outdoor_temp"] = dd.get("Temperature")
        if dd.get("time_utc"):
            d["outdoor_at"] = datetime.fromtimestamp(dd["time_utc"], TZ)
        d["temp_series"] = measure(token, station["_id"], outdoor["_id"], "30min", "temperature", begin)
    if rain:
        # sum_rain_24 v dashboard_data je od půlnoci, klouzavých 24 h jen přes getmeasure
        d["rain_series"] = measure(token, station["_id"], rain["_id"], "1hour", "sum_rain", begin)
    return d


def demo():
    now = datetime.now(TZ).replace(second=0, microsecond=0)
    rnd = random.Random(7)
    temps = [(now - timedelta(minutes=30 * i), 8 + 5 * math.cos(((now - timedelta(minutes=30 * i)).hour - 14) / 24 * 2 * math.pi) + rnd.uniform(-0.3, 0.3))
             for i in range(48, -1, -1)]
    rain = [(now - timedelta(hours=i), max(0.0, rnd.gauss(0.6, 1.2)) if 4 < i < 14 else 0.0) for i in range(24, 0, -1)]
    return {"now": now, "indoor_temp": 21.4, "co2": 812, "outdoor_temp": temps[-1][1], "outdoor_at": now,
            "temp_series": temps, "rain_series": rain}


# --- Vykreslení --------------------------------------------------------------

def fmt(v, digits=1):
    return "–" if v is None else f"{v:.{digits}f}".replace(".", ",").replace("-", "−")


def render(d, path, size):
    """Vykreslí obrázky podle HUB_STYLE a vrátí seznam souborů.
    "set" (výchozí): tři obrazy z dat (Mondrian, Mucha, Kupka).
    "minimal": jedna fotka s údaji v rohu. "dashboard": tmavý dashboard s grafy."""
    style = os.environ.get("HUB_STYLE") or "set"
    if style == "dashboard":
        render_dashboard(d, path, size)
        return [path]
    if style == "minimal":
        render_photo(d, path, size, "bg.jpg", with_minmax=True)
        return [path]
    base = os.path.splitext(path)[0]
    paths = [f"{base}-1.png", f"{base}-2.png", f"{base}-3.png"]
    render_mondrian(d, paths[0], size)
    render_mucha(d, paths[1], size)
    render_kupka(d, paths[2], size)
    return paths


def _here(name):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


def _cover(img, w, h):
    """Oříznout obrázek na poměr w:h a zmenšit na w×h."""
    from PIL import Image

    bw, bh = img.size
    if bw / bh > w / h:
        nw = int(bh * w / h)
        img = img.crop(((bw - nw) // 2, 0, (bw + nw) // 2, bh))
    else:
        nh = int(bw * h / w)
        img = img.crop((0, (bh - nh) // 2, bw, (bh + nh) // 2))
    return img.resize((w, h), Image.LANCZOS)


def render_photo(d, path, size, background, with_minmax):
    """Skutečná fotografie a pár malých řádků v pravém horním rohu.
    Fotorámeček Google Fotek vyřazuje obrázky s větším množstvím textu
    (dokumenty, dashboardy), malé údaje v rohu propustí."""
    import matplotlib.patheffects as pe
    from PIL import Image

    w, h = (int(x) for x in size.lower().split("x"))
    dpi = 100
    s = h / 600
    bg = _cover(Image.open(_here(background)).convert("RGB"), w, h)

    fig = plt.figure(figsize=(w / dpi, h / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.imshow(bg, extent=(0, 1, 0, 1), aspect="auto")
    # jemné ztmavení v pravém horním rohu kvůli čitelnosti
    import numpy as np
    yy, xx = np.mgrid[0:1:120j, 0:1:200j]
    dist = np.hypot((1 - xx) * w / h, yy)
    shade = np.zeros((120, 200, 4))
    shade[..., 3] = np.clip(0.55 - 0.9 * dist, 0, 0.55)
    ax.imshow(shade, extent=(0, 1, 0, 1), aspect="auto", origin="upper")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    shadow = [pe.withStroke(linewidth=4 * s, foreground=(0, 0, 0, 0.45))]
    temps = [v for _, v in d["temp_series"]]
    rain_total = sum(v for _, v in d["rain_series"])
    lines = [(f"{fmt(d['outdoor_temp'])}°", 36)]
    if with_minmax and temps:
        lines.append((f"{fmt(min(temps))}° / {fmt(max(temps))}°", 20))
    lines.append((f"{fmt(rain_total)} mm", 22))
    y = 0.90
    for text, fs in lines:
        fig.text(0.96, y, text, color="white", fontsize=fs * s, ha="right", path_effects=shadow)
        y -= (fs + 12) / 600
    fig.savefig(path, dpi=dpi)
    plt.close(fig)


def _mix(a, b, k):
    return tuple(x + (y - x) * k for x, y in zip(a, b))


def _canvas(w, h):
    """Plátno se souřadnicemi x 0..w/h, y 0..1 (kruhy zůstanou kulaté)."""
    dpi = 100
    fig = plt.figure(figsize=(w / dpi, h / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, w / h)
    ax.set_ylim(0, 1)
    ax.axis("off")
    return fig, ax


def _text_path(text, x, y, height, max_width):
    """Obrys textu jako Path s levým dolním rohem v (x, y)."""
    from matplotlib.textpath import TextPath
    from matplotlib.transforms import Affine2D

    tp = TextPath((0, 0), text, size=1, prop={"weight": "bold"})
    v = tp.vertices
    tw, th = v[:, 0].max() - v[:, 0].min(), v[:, 1].max() - v[:, 1].min()
    sc = min(height / max(th, 1e-6), max_width / max(tw, 1e-6))
    return (Affine2D().translate(-v[:, 0].min(), -v[:, 1].min()).scale(sc).translate(x, y)
            .transform_path(tp))


def _dab_fill(ax, path, palette, rnd, n, lw, alpha=0.8, horizontal=True):
    """Vyplní tvar krátkými tahy štětcem v barvách z palety."""
    import numpy as np

    (x0, y0), (x1, y1) = path.get_extents().get_points()
    pts = np.column_stack([np.random.default_rng(rnd.randrange(1 << 30)).uniform(x0, x1, n * 3),
                           np.random.default_rng(rnd.randrange(1 << 30)).uniform(y0, y1, n * 3)])
    # pravidlo sudý–lichý, aby díry v písmenech (0, 8, °) zůstaly prázdné
    from matplotlib.path import Path

    inside = np.zeros(len(pts), dtype=int)
    for poly in path.to_polygons():
        inside += Path(poly).contains_points(pts)
    pts = pts[inside % 2 == 1][:n]
    for x, y in pts:
        dx = rnd.uniform(0.008, 0.02)
        dy = rnd.uniform(-0.004, 0.004) if horizontal else rnd.uniform(0.008, 0.02)
        ax.plot([x, x + dx], [y, y + dy], color=rnd.choice(palette), lw=rnd.uniform(*lw),
                alpha=alpha, solid_capstyle="round")


def _data_texts(d):
    temps = [v for _, v in d["temp_series"]]
    rain_total = sum(v for _, v in d["rain_series"])
    t_now = d["outdoor_temp"] if d["outdoor_temp"] is not None else 0.0
    minmax = f"{fmt(min(temps))}° / {fmt(max(temps))}°" if temps else None
    return t_now, f"{fmt(t_now)}°", minmax, f"{fmt(rain_total)} mm"


def _finish(path, s, mode=5, blur=0.5):
    """Lehce slít barvy do skvrn (malířská textura)."""
    from PIL import Image, ImageFilter

    img = Image.open(path).convert("RGB")
    img = img.filter(ImageFilter.ModeFilter(size=max(3, int(mode * s)))).filter(ImageFilter.GaussianBlur(blur * s))
    img.save(path)


def render_mucha(d, path, size):
    """Secese à la Alfons Mucha: krémové pozadí, ornamentální rám, svatozář
    s paprsky a věncem 24 hodinových kruhů (vyplněný = v tu hodinu pršelo),
    rostlinné úponky a průběh teploty za 24 h jako vlnící se stuha.
    Barva svatozáře se s teplotou mění od holubí modři ke zlaté."""
    import random

    import numpy as np
    from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, PathPatch, Rectangle

    w, h = (int(x) for x in size.lower().split("x"))
    s = h / 600
    A = w / h
    rnd = random.Random(int(d["now"].timestamp()) // 1800 + 3)
    t_now, temp, minmax, rain = _data_texts(d)
    k = min(1.0, max(0.0, (t_now + 10) / 35))
    ink = (0.28, 0.20, 0.14)
    cream = (0.96, 0.91, 0.80)
    gold = _mix((0.55, 0.70, 0.82), (0.92, 0.70, 0.30), k)
    sage = (0.55, 0.63, 0.45)
    rose = (0.86, 0.60, 0.56)

    fig, ax = _canvas(w, h)
    ax.add_patch(Rectangle((0, 0), A, 1, color=cream))
    for _ in range(1500):  # papírová textura
        x, y = rnd.uniform(0, A), rnd.random()
        ax.plot([x, x + 0.01], [y, y], color=_mix(cream, (0.85, 0.78, 0.62), rnd.random()),
                lw=rnd.uniform(2, 6) * s, alpha=0.25)

    # rám
    for inset, lw in [(0.025, 6), (0.045, 2)]:
        ax.add_patch(FancyBboxPatch((inset, inset), A - 2 * inset, 1 - 2 * inset,
                                    boxstyle=f"round,pad=0,rounding_size={0.05 - inset / 2}",
                                    fill=False, edgecolor=ink, lw=lw * s, zorder=5))

    # svatozář
    cx, cy, R = A * 0.58, 0.54, 0.40
    ax.add_patch(Circle((cx, cy), R, color=gold, alpha=0.9, zorder=1))
    for i in range(48):  # paprsky
        ang = np.radians(i * 7.5)
        ax.plot([cx + 0.12 * np.cos(ang), cx + R * 0.93 * np.cos(ang)],
                [cy + 0.12 * np.sin(ang), cy + R * 0.93 * np.sin(ang)],
                color=_mix(gold, cream, 0.45), lw=(3 if i % 2 else 6) * s, alpha=0.8, zorder=2)
    for r, lw in [(R, 5), (R * 0.8, 2), (R * 0.62, 3)]:
        ax.add_patch(Circle((cx, cy), r, fill=False, edgecolor=ink, lw=lw * s, zorder=3))
    ax.add_patch(Circle((cx, cy), R * 0.62, color=_mix(cream, gold, 0.15), zorder=2.5))

    # věnec 24 hodin: nahoře teď, po směru hodinových ručiček do minulosti
    end = d["now"]
    rain_by_hour = {int((end - t).total_seconds() // 3600): mm for t, mm in d["rain_series"]}
    for i in range(24):
        ang = np.radians(90 - i * 15 - 7.5)
        px, py = cx + R * 0.9 * np.cos(ang), cy + R * 0.9 * np.sin(ang)
        wet = rain_by_hour.get(i, 0) > 0
        ax.add_patch(Circle((px, py), 0.022, facecolor=(0.35, 0.55, 0.65) if wet else cream,
                            edgecolor=ink, lw=2 * s, zorder=4))

    # úponky po stranách (levý dolní roh nechává volný pro hodiny Hubu)
    for x0, sign in [(0.12, 1), (A - 0.12, -1)]:
        ys = np.linspace(0.42 if sign > 0 else 0.10, 0.92, 120)
        xs = x0 + sign * 0.03 * np.sin(ys * 14)
        ax.plot(xs, ys, color=ink, lw=6 * s, zorder=4)
        ax.plot(xs, ys, color=sage, lw=3 * s, zorder=4)
        for j in range(0, 120, 12):
            ang = 35 if (j // 12) % 2 else -35
            ax.add_patch(Ellipse((xs[j] + sign * 0.03, ys[j]), 0.07, 0.03, angle=ang, facecolor=sage,
                                 edgecolor=ink, lw=2 * s, zorder=4))
        ax.add_patch(Circle((xs[-1], ys[-1] + 0.02), 0.03, facecolor=rose, edgecolor=ink, lw=3 * s, zorder=4))

    # stuha = průběh teploty za 24 h
    if d["temp_series"]:
        tx = np.array([0.30 + (A - 0.45) * (1 - (end - t).total_seconds() / 86400) for t, _ in d["temp_series"]])
        ty = np.array([v for _, v in d["temp_series"]])
        ry = 0.06 + 0.16 * (ty - ty.min()) / max(ty.max() - ty.min(), 1.0)
        ax.plot(tx, ry, color=ink, lw=14 * s, solid_capstyle="round", zorder=6)
        ax.plot(tx, ry, color=gold, lw=8 * s, solid_capstyle="round", zorder=6)
        ax.plot(tx, ry, color=cream, lw=2 * s, solid_capstyle="round", zorder=6)

    # údaje uvnitř svatozáře, tmavé tahy s krémovým lemem
    for txt, y, hgt, mw, lw in [(temp, cy - 0.03, 0.17, R * 1.1, 3)] + \
            ([(minmax, cy - 0.12, 0.065, R * 1.0, 1.2)] if minmax else []) + [(rain, cy - 0.21, 0.065, R * 0.8, 1.2)]:
        tp = _text_path(txt, 0, 0, hgt, mw)
        (x0, _), (x1, _) = tp.get_extents().get_points()
        tp = _text_path(txt, cx - (x1 - x0) / 2, y, hgt, mw)
        ax.add_patch(PathPatch(tp, facecolor=ink, edgecolor=ink, lw=lw * 0.5 * s, zorder=7))

    fig.savefig(path, dpi=100)
    plt.close(fig)
    _finish(path, s, mode=3, blur=0.4)


def render_mondrian(d, path, size):
    """De Stijl à la Piet Mondrian: bílá pole, silná černá mřížka, základní
    barvy. Spodní pás je 24 hodin (vlevo před 24 h, vpravo teď): výška
    barevného pole = teplota, červená = teplejší polovina dne, žlutá = chladnější,
    modrá = pršelo. Údaje jsou v bílých polích."""
    import numpy as np
    from matplotlib.patches import PathPatch, Rectangle

    w, h = (int(x) for x in size.lower().split("x"))
    s = h / 600
    A = w / h
    t_now, temp, minmax, rain = _data_texts(d)
    black, white = (0.08, 0.08, 0.08), (0.97, 0.96, 0.93)
    red, yellow, blue = (0.80, 0.13, 0.12), (0.97, 0.80, 0.10), (0.10, 0.25, 0.62)
    lw = 9 * s

    fig, ax = _canvas(w, h)
    ax.add_patch(Rectangle((0, 0), A, 1, color=white))

    # spodní pás: graf 24 hodin
    end = d["now"]
    base, top = 0.0, 0.36
    temps = [v for _, v in d["temp_series"]]
    lo, hi = (min(temps), max(temps)) if temps else (0, 1)
    mid = (lo + hi) / 2
    rain_by_hour = {int((end - t).total_seconds() // 3600): mm for t, mm in d["rain_series"]}
    cw = A / 24
    for i in range(24):
        ago = 23 - i
        hour_t = [v for t, v in d["temp_series"] if int((end - t).total_seconds() // 3600) == ago]
        tv = np.mean(hour_t) if hour_t else mid
        val = (tv - lo) / max(hi - lo, 1.0)
        col = blue if rain_by_hour.get(ago, 0) > 0 else (red if tv >= mid else yellow)
        ax.add_patch(Rectangle((i * cw, base), cw, 0.06 + (top - 0.08) * val, color=col))
        ax.plot([i * cw, i * cw], [base, top], color=black, lw=lw * (0.6 if i % 6 else 1.0))
    ax.plot([0, A], [top, top], color=black, lw=lw * 1.3)

    # horní kompozice
    xs = A * 0.64
    ax.plot([xs, xs], [top, 1], color=black, lw=lw * 1.3)
    ax.plot([xs, A], [0.68, 0.68], color=black, lw=lw)
    ax.plot([A * 0.91, A * 0.91], [0.68, 1], color=black, lw=lw)
    ax.add_patch(Rectangle((A * 0.91, 0.68), A * 0.09, 0.32, color=red if t_now >= 10 else blue))
    ax.add_patch(Rectangle((0, 0.88), A * 0.10, 0.12, color=yellow))
    ax.plot([A * 0.10, A * 0.10], [0.88, 1], color=black, lw=lw)
    ax.plot([0, A * 0.10], [0.88, 0.88], color=black, lw=lw)

    def put(txt, x0, x1, y0, y1, frac):
        tp = _text_path(txt, 0, 0, (y1 - y0) * frac, (x1 - x0) * 0.85)
        (a0, b0), (a1, b1) = tp.get_extents().get_points()
        tp = _text_path(txt, (x0 + x1) / 2 - (a1 - a0) / 2, (y0 + y1) / 2 - (b1 - b0) / 2,
                        (y1 - y0) * frac, (x1 - x0) * 0.85)
        ax.add_patch(PathPatch(tp, facecolor=black, edgecolor="none"))

    put(temp, A * 0.10, xs, top, 0.88, 0.55)
    if minmax:
        put(minmax, xs, A * 0.91, 0.68, 1.0, 0.30)
    put(rain, xs, A, top, 0.68, 0.32)

    fig.savefig(path, dpi=100)
    plt.close(fig)


def render_kupka(d, path, size):
    """Orfismus à la František Kupka (Amorfa, Newtonovy kotouče): soustředné
    barevné kotouče rozdělené na výseče a svislé plochy. Teplota posouvá
    paletu od chladných modrofialových k teplým červenožlutým, svislé pruhy
    vlevo jsou hodiny posledních 24 h (výška = teplota, modrá = pršelo)."""
    import random

    import numpy as np
    from matplotlib.patches import PathPatch, Rectangle, Wedge

    w, h = (int(x) for x in size.lower().split("x"))
    s = h / 600
    A = w / h
    rnd = random.Random(int(d["now"].timestamp()) // 1800 + 7)
    t_now, temp, minmax, rain = _data_texts(d)
    k = min(1.0, max(0.0, (t_now + 10) / 35))
    cold = [(0.16, 0.30, 0.72), (0.42, 0.24, 0.62), (0.20, 0.55, 0.75), (0.85, 0.30, 0.45), (0.96, 0.80, 0.30)]
    warm = [(0.88, 0.22, 0.18), (0.98, 0.62, 0.15), (0.98, 0.84, 0.25), (0.22, 0.35, 0.75), (0.55, 0.25, 0.60)]
    nw = round(len(warm) * k)
    pal = warm[:nw] + cold[:len(cold) - nw]
    rnd.shuffle(pal)

    fig, ax = _canvas(w, h)
    ax.add_patch(Rectangle((0, 0), A, 1, color=(0.96, 0.92, 0.82)))

    # svislé plochy = posledních 24 h
    end = d["now"]
    temps = [v for _, v in d["temp_series"]]
    lo, hi = (min(temps), max(temps)) if temps else (0, 1)
    rain_by_hour = {}
    for t, mm in d["rain_series"]:
        rain_by_hour[int((end - t).total_seconds() // 3600)] = mm
    for i in range(24):
        hour_t = [v for t, v in d["temp_series"] if int((end - t).total_seconds() // 3600) == 23 - i]
        val = (np.mean(hour_t) - lo) / max(hi - lo, 1.0) if hour_t else 0.5
        col = (0.20, 0.40, 0.85) if rain_by_hour.get(23 - i, 0) > 0 else pal[i % 3]
        x = 0.02 + i * 0.033
        ax.add_patch(Rectangle((x, 0.03), 0.026, 0.12 + 0.30 * val, color=col, alpha=0.75, lw=0))

    # graf jako ciferník: vnější prstenec velkého kotouče = 24 hodin (nahoře teď,
    # po směru hodinových ručiček do minulosti); tloušťka = teplota, modrá = pršelo
    cx, cy, R = A * 0.70, 0.50, 0.33
    for i in range(24):
        hour_t = [v for t, v in d["temp_series"] if int((end - t).total_seconds() // 3600) == i]
        val = (np.mean(hour_t) - lo) / max(hi - lo, 1.0) if hour_t else 0.5
        col = (0.20, 0.40, 0.85) if rain_by_hour.get(i, 0) > 0 else pal[i % len(pal)]
        a0 = 90 - (i + 1) * 15
        ax.add_patch(Wedge((cx, cy), R + 0.03 + 0.12 * val, a0 + 0.8, a0 + 15 - 0.8,
                           width=0.03 + 0.12 * val, color=col, alpha=0.95, lw=0))

    # Newtonovy kotouče
    for cx, cy, R, start in [(A * 0.70, 0.50, 0.32, 0), (A * 0.97, 0.95, 0.20, 45)]:
        r = R
        j = 0
        while r > 0.03:
            n = rnd.choice([3, 4, 6])
            off = start + rnd.uniform(0, 90)
            for q in range(n):
                ax.add_patch(Wedge((cx, cy), r, off + q * 360 / n, off + (q + 1) * 360 / n,
                                   width=r * 0.28, color=pal[(j + q) % len(pal)], alpha=0.9, lw=0))
            r *= 0.72
            j += 1

    # údaje jako ploché barevné tvary s tmavým obrysem
    dark = (0.12, 0.10, 0.18)
    texts = [(_text_path(temp, 0.08, 0.50, 0.38, A * 0.60), (1.0, 0.98, 0.94), 5)]
    if minmax:
        texts.append((_text_path(minmax, A * 0.52, 0.20, 0.11, A * 0.44), (1.0, 0.98, 0.94), 3))
    texts.append((_text_path(rain, A * 0.52, 0.05, 0.11, A * 0.44), (0.85, 0.92, 1.0), 3))
    for tp, col, lw in texts:
        ax.add_patch(PathPatch(tp, facecolor=col, edgecolor=dark, lw=lw * s, alpha=0.92))

    fig.savefig(path, dpi=100)
    plt.close(fig)
    _finish(path, s, mode=3, blur=0.4)


def render_dashboard(d, path, size):
    w, h = (int(x) for x in size.lower().split("x"))
    dpi = 100
    fig = plt.figure(figsize=(w / dpi, h / dpi), dpi=dpi, facecolor=BG)
    s = h / 600  # škálování písma podle výšky

    temps = [v for _, v in d["temp_series"]]
    rain_total = sum(v for _, v in d["rain_series"])

    # Nest Hub kreslí ve fotorámečku vlevo dole hodiny, datum a počasí
    # (zhruba 30 % šířky × 40 % výšky), proto tam nic není.

    # vlevo nahoře: venkovní teplota a doma
    fig.text(0.05, 0.86, "Venku", color=MUTED, fontsize=22 * s)
    fig.text(0.05, 0.60, f"{fmt(d['outdoor_temp'])}°", color=TEMP, fontsize={3: 120, 4: 100}.get(len(fmt(d["outdoor_temp"])), 82) * s, fontweight="bold")
    if temps:
        fig.text(0.05, 0.48, f"min {fmt(min(temps))}°   max {fmt(max(temps))}°   (24 h)", color=FG, fontsize=18 * s)
    fig.text(0.05, 0.42, f"Doma {fmt(d['indoor_temp'])}°   CO₂ {fmt(d['co2'], 0)} ppm", color=MUTED, fontsize=16 * s)

    # vpravo: srážky a pod nimi průběh teploty
    fig.text(0.56, 0.86, "Srážky za 24 h", color=MUTED, fontsize=22 * s)
    fig.text(0.56, 0.74, f"{fmt(rain_total)} mm", color=RAIN, fontsize=48 * s, fontweight="bold")

    ax_r = fig.add_axes([0.56, 0.45, 0.40, 0.22], facecolor=BG)
    if d["rain_series"]:
        x, y = zip(*d["rain_series"])
        ax_r.bar(x, y, width=1 / 24 * 0.8, align="edge", color=RAIN)
        ax_r.set_ylim(0, max(2.0, max(y) * 1.15))
    else:
        ax_r.set_ylim(0, 2.0)

    fig.text(0.56, 0.35, "Teplota venku za 24 h", color=MUTED, fontsize=14 * s)
    ax_t = fig.add_axes([0.56, 0.10, 0.40, 0.22], facecolor=BG)
    if d["temp_series"]:
        x, y = zip(*d["temp_series"])
        ax_t.plot(x, y, color=TEMP, lw=2.5 * s)
        ax_t.fill_between(x, y, min(y) - 1, color=TEMP, alpha=0.12)
        ax_t.set_ylim(min(y) - 1, max(y) + 1)

    end = d["now"]
    for ax in (ax_t, ax_r):
        ax.set_xlim(end - timedelta(hours=24), end)
        ax.xaxis.set_major_locator(mdates.HourLocator(byhour=range(0, 24, 6), tz=TZ))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=TZ))
        ax.tick_params(colors=MUTED, labelsize=12 * s, length=0)
        ax.tick_params(axis="x", pad=8 * s)
        for side, spine in ax.spines.items():
            spine.set_visible(side == "bottom")
            spine.set_color("#2a323a")
        ax.grid(axis="y", color="#2a323a", lw=0.8)
        ax.set_axisbelow(True)
        ax.yaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}".replace("-", "−")))

    # čas aktualizace vpravo nahoře (aby šlo poznat zastaralý obrázek)
    at = d["outdoor_at"] or d["now"]
    fig.text(0.96, 0.95, f"aktualizace {at:%-d. %-m. %H:%M}", color=MUTED, fontsize=13 * s, ha="right")

    fig.savefig(path, dpi=dpi, facecolor=BG)
    plt.close(fig)


# --- Google Fotky ------------------------------------------------------------

def google_token():
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "grant_type": "refresh_token",
        "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"],
        "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
    }, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def album_id(session, title):
    """Najde album vytvořené touto aplikací, případně ho založí."""
    page = None
    while True:
        r = session.get(f"{PHOTOS}/albums", params={"pageSize": 50, "excludeNonAppCreatedData": "true",
                                                     **({"pageToken": page} if page else {})}, timeout=30)
        r.raise_for_status()
        data = r.json()
        for a in data.get("albums", []):
            if a.get("title") == title:
                return a["id"]
        page = data.get("nextPageToken")
        if not page:
            break
    r = session.post(f"{PHOTOS}/albums", json={"album": {"title": title}}, timeout=30)
    r.raise_for_status()
    return r.json()["id"]


def as_photo(src_path, i):
    """Uloží obrázek jako JPG s EXIF jako z fotoaparátu (fotorámeček Google
    Fotek vynechává obrázky, které vypadají jako snímky obrazovky)."""
    from PIL import Image

    img = Image.open(src_path).convert("RGB")
    now = datetime.now(TZ)
    t = (now + timedelta(seconds=i)).strftime("%Y:%m:%d %H:%M:%S")
    exif = Image.Exif()
    exif[0x010F] = "Netatmo"          # Make
    exif[0x0110] = "Weather Station"  # Model
    exif[0x0132] = t                  # DateTime
    sub = exif.get_ifd(0x8769)
    sub[0x9003] = t                   # DateTimeOriginal
    sub[0xA420] = f"{now:%Y%m%d%H%M%S}{i:02d}".ljust(32, "0")  # ImageUniqueID
    path = f"{os.path.splitext(src_path)[0]}-upload.jpg"
    img.save(path, "JPEG", quality=92, exif=exif)
    return path


def upload(paths, title):
    """Nahraje obrázky do alba a starší z něj odebere. S jedinou fotkou v albu
    ukazuje Hub náhodné obrázky, proto se nahrávají aspoň dva různé."""
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {google_token()}"
    aid = album_id(session, title)

    old = []
    page = None
    while True:
        r = session.post(f"{PHOTOS}/mediaItems:search", json={"albumId": aid, "pageSize": 100,
                                                               **({"pageToken": page} if page else {})}, timeout=30)
        r.raise_for_status()
        data = r.json()
        old += [m["id"] for m in data.get("mediaItems", [])]
        page = data.get("nextPageToken")
        if not page:
            break

    items = []
    stamp = f"{datetime.now(TZ):%Y%m%d-%H%M}"
    for i, jpg in enumerate(as_photo(p, i) for i, p in enumerate(paths)):
        with open(jpg, "rb") as f:
            r = session.post(f"{PHOTOS}/uploads", data=f.read(), headers={
                "Content-Type": "application/octet-stream",
                "X-Goog-Upload-Content-Type": "image/jpeg",
                "X-Goog-Upload-Protocol": "raw",
            }, timeout=60)
        r.raise_for_status()
        items.append({"simpleMediaItem": {"uploadToken": r.text, "fileName": f"netatmo-{stamp}-{i + 1}.jpg"}})
    r = session.post(f"{PHOTOS}/mediaItems:batchCreate", json={"albumId": aid, "newMediaItems": items}, timeout=60)
    r.raise_for_status()

    # v albu nechat jen nově nahrané obrázky (z knihovny Fotek API mazat neumí)
    for i in range(0, len(old), 50):
        session.post(f"{PHOTOS}/albums/{aid}:batchRemoveMediaItems",
                     json={"mediaItemIds": old[i:i + 50]}, timeout=30).raise_for_status()
    print(f"nahráno {len(items)}× netatmo-{stamp}, z alba odebráno {len(old)} starších")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--demo", metavar="PNG", help="vykreslit vymyšlená data do souboru a skončit")
    p.add_argument("--state", default="state.json", help="soubor se stavem (refresh token Netatmo)")
    p.add_argument("--out", default="hub.png")
    p.add_argument("--no-upload", action="store_true", help="jen vykreslit, nenahrávat do Google Fotek")
    p.add_argument("--plain-test", action="store_true", help="nahrát do alba jen čistou fotku bg.jpg bez textu (test filtru fotorámečku)")
    args = p.parse_args()
    size = os.environ.get("HUB_SIZE") or "2048x1200"

    if args.demo:
        print("\n".join(render(demo(), args.demo, size)))
        return

    if args.plain_test:
        upload([_here("bg.jpg")], os.environ.get("GPHOTOS_ALBUM") or "Netatmo Hub")
        return

    state = {}
    if os.path.exists(args.state):
        with open(args.state) as f:
            state = json.load(f)
    try:
        data = fetch(state)
    finally:
        with open(args.state, "w") as f:
            json.dump(state, f)
    paths = render(data, args.out, size)
    if args.no_upload:
        print(f"vykresleno do {', '.join(paths)}, upload vypnutý")
        return
    upload(paths, os.environ.get("GPHOTOS_ALBUM") or "Netatmo Hub")


if __name__ == "__main__":
    sys.exit(main())

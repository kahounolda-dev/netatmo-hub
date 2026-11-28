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

# Netatmo API občas krátce vrací 5xx; GET dotazy zkusit znovu (POST na token
# ne, refresh token se při úspěchu mění)
_retry = requests.adapters.HTTPAdapter(max_retries=requests.adapters.Retry(
    total=4, backoff_factor=5, status_forcelist=(500, 502, 503, 504), allowed_methods=frozenset({"GET"})))
http = requests.Session()
http.mount("https://", _retry)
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
    r = http.get(f"{NETATMO}/api/getmeasure", headers={"Authorization": f"Bearer {token}"}, params={
        "device_id": device_id, "module_id": module_id, "scale": scale, "type": mtype,
        "date_begin": int(begin), "optimize": "false", "real_time": "true",
    }, timeout=30)
    r.raise_for_status()
    body = r.json().get("body") or {}
    return sorted((datetime.fromtimestamp(int(ts), TZ), v[0]) for ts, v in body.items() if v and v[0] is not None)


def fetch(state):
    token = netatmo_token(state)
    r = http.get(f"{NETATMO}/api/getstationsdata", headers={"Authorization": f"Bearer {token}"}, timeout=30)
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
    "set" (výchozí): tři obrazy z dat (Lada podle ročního období, Mucha, Kupka).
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
    render_lada(d, paths[0], size)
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
    if d.get("indoor_temp") is not None:
        lines.append((f"⌂ {fmt(d['indoor_temp'])}°", 20))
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


def _outlined_texts(ax, d, s, A, big=(0.08, 0.50, 0.38, 0.60), small_x=0.52, small_w=0.44, small_y=(0.30, 0.17, 0.04, 0.10),
                    fill=(1.0, 0.98, 0.94), rain_fill=(0.85, 0.92, 1.0), dark=(0.12, 0.10, 0.18)):
    """Údaje jako ploché světlé tvary s tmavým obrysem přes rušnou scénu.
    Tmavý text na klidném světlém podkladu fotorámeček vyřazuje jako dokument,
    tahle podoba (ověřeno na Kupkovi) projde."""
    from matplotlib.patches import PathPatch

    _, temp, minmax, rain = _data_texts(d)
    x, y, hgt, mw = big
    texts = [(_text_path(temp, x, y, hgt, A * mw), fill, 5)]
    if minmax:
        texts.append((_text_path(minmax, A * small_x, small_y[0], small_y[-1], A * small_w), fill, 3))
    texts.append((_text_path(rain, A * small_x, small_y[1], small_y[-1], A * small_w), rain_fill, 3))
    if d.get("indoor_temp") is not None and len(small_y) > 3:
        # teplota doma, ikonka domečku místo slova
        texts.append((_text_path(f"⌂ {fmt(d['indoor_temp'])}°", A * small_x, small_y[2], small_y[-1],
                                 A * small_w), (1.0, 0.90, 0.75), 3))
    for tp, col, lw in texts:
        ax.add_patch(PathPatch(tp, facecolor=col, edgecolor=dark, lw=lw * s, alpha=0.95, zorder=20))


def _spiral(ax, x, y, r, turns, ang0, color, lw, zorder, flip=1, aspect=1.0):
    """Secesní kudrlinka: Archimédova spirála."""
    import numpy as np

    th = np.linspace(0, turns * 2 * np.pi, 120)
    rr = r * (1 - th / th[-1])
    ax.plot(x + flip * rr * np.cos(th + ang0) * aspect, y + rr * np.sin(th + ang0), color=color, lw=lw,
            solid_capstyle="round", zorder=zorder)


def render_mucha(d, path, size):
    """Secese à la Alfons Mucha: dívka s vlasy z kudrlinek, květinovou korunkou
    a draperií před svatozáří. Barva svatozáře se s teplotou mění od holubí
    modři ke zlaté, věnec 24 kroužků kolem ní = hodiny (modrý = pršelo),
    průběh teploty za 24 h je vlnící se stuha dole."""
    import random

    import numpy as np
    from matplotlib.patches import Arc, Circle, Ellipse, Polygon, Rectangle

    w, h = (int(x) for x in size.lower().split("x"))
    s = h / 600
    A = w / h
    rnd = random.Random(int(d["now"].timestamp()) // 1800 + 3)
    t_now = _data_texts(d)[0]
    k = min(1.0, max(0.0, (t_now + 10) / 35))
    ink = (0.28, 0.18, 0.12)
    cream = (0.96, 0.90, 0.78)
    gold = _mix((0.55, 0.70, 0.82), (0.92, 0.70, 0.30), k)
    sage, rose = (0.55, 0.63, 0.45), (0.86, 0.58, 0.55)
    hair, hair_hi = (0.62, 0.30, 0.18), (0.80, 0.48, 0.28)
    skin = (0.97, 0.87, 0.77)

    fig, ax = _canvas(w, h)
    ax.add_patch(Rectangle((0, 0), A, 1, color=_mix(cream, gold, 0.25)))
    # pozadí: mozaika oblouků a kudrlinek
    for _ in range(60):
        _spiral(ax, rnd.uniform(0, A), rnd.uniform(0, 1), rnd.uniform(0.03, 0.08), rnd.uniform(1, 2),
                rnd.uniform(0, 6.3), _mix(cream, gold, 0.6), 2.5 * s, 1, flip=rnd.choice([1, -1]))

    fx, fy = A * 0.66, 0.60  # hlava
    R = 0.40
    ax.add_patch(Circle((fx, fy), R, color=gold, zorder=2))
    for i in range(48):
        a = np.radians(i * 7.5)
        ax.plot([fx + 0.16 * np.cos(a), fx + R * 0.95 * np.cos(a)], [fy + 0.16 * np.sin(a), fy + R * 0.95 * np.sin(a)],
                color=_mix(gold, cream, 0.5), lw=(3 if i % 2 else 6) * s, zorder=3)
    for r, lw in [(R, 5), (R * 0.78, 2)]:
        ax.add_patch(Circle((fx, fy), r, fill=False, edgecolor=ink, lw=lw * s, zorder=4))
    end = d["now"]
    rain_by_hour = {int((end - t).total_seconds() // 3600): mm for t, mm in d["rain_series"]}
    for i in range(24):
        a = np.radians(90 - i * 15 - 7.5)
        ax.add_patch(Circle((fx + R * 0.89 * np.cos(a), fy + R * 0.89 * np.sin(a)), 0.022,
                            facecolor=(0.30, 0.52, 0.66) if rain_by_hour.get(i, 0) > 0 else cream,
                            edgecolor=ink, lw=2 * s, zorder=5))

    # vlasy: hmota a kudrlinky splývající dolů
    ax.add_patch(Ellipse((fx, fy - 0.02), 0.34, 0.40, facecolor=hair, edgecolor=ink, lw=3 * s, zorder=6))
    for i in range(26):
        side = 1 if i % 2 else -1
        yy = fy + 0.10 - i * 0.018
        xx = fx + side * (0.12 + 0.05 * np.sin(i * 0.9) + i * 0.004)
        _spiral(ax, xx, yy, 0.035 + rnd.uniform(0, 0.025), 1.6, rnd.uniform(0, 6.3), ink, 7 * s, 7, flip=side)
        _spiral(ax, xx, yy, 0.035 + rnd.uniform(0, 0.025), 1.6, rnd.uniform(0, 6.3), hair_hi, 4 * s, 7, flip=side)

    # draperie a ramena
    ax.add_patch(Polygon([(fx - 0.30, 0.0), (fx - 0.20, 0.30), (fx - 0.05, 0.40), (fx + 0.05, 0.40),
                          (fx + 0.20, 0.30), (fx + 0.30, 0.0)], closed=True, facecolor=sage,
                         edgecolor=ink, lw=4 * s, zorder=8))
    for j in range(5):
        xs = np.linspace(fx - 0.22 + j * 0.11, fx - 0.16 + j * 0.08, 30)
        ax.plot(xs + 0.02 * np.sin(np.linspace(0, 6, 30)), np.linspace(0.02, 0.34, 30), color=ink, lw=2 * s, zorder=9)
    ax.add_patch(Rectangle((fx - 0.035, 0.38), 0.07, 0.10, facecolor=skin, edgecolor=ink, lw=3 * s, zorder=8))

    # obličej se zavřenýma očima
    ax.add_patch(Ellipse((fx, fy - 0.02), 0.17, 0.24, facecolor=skin, edgecolor=ink, lw=3 * s, zorder=10))
    for ex in (-0.035, 0.035):
        ax.add_patch(Arc((fx + ex, fy + 0.0), 0.04, 0.02, theta1=180, theta2=360, color=ink, lw=3 * s, zorder=11))
    ax.add_patch(Arc((fx, fy - 0.08), 0.03, 0.015, theta1=180, theta2=360, color=(0.75, 0.35, 0.35), lw=3 * s, zorder=11))
    ax.plot([fx, fx - 0.008, fx + 0.004], [fy - 0.015, fy - 0.05, fy - 0.052], color=ink, lw=2 * s, zorder=11)

    # květinová korunka
    for i in range(7):
        a = np.radians(150 - i * 20)
        cx, cy = fx + 0.11 * np.cos(a), fy + 0.10 + 0.07 * np.sin(a)
        ax.add_patch(Circle((cx, cy), 0.028, facecolor=rose if i % 2 else (0.95, 0.85, 0.55),
                            edgecolor=ink, lw=2.5 * s, zorder=12))
        ax.add_patch(Circle((cx, cy), 0.009, color=ink, zorder=13))

    # stuha = průběh teploty za 24 h
    if d["temp_series"]:
        tx = np.array([A * 0.42 + A * 0.54 * (1 - (end - t).total_seconds() / 86400) for t, _ in d["temp_series"]])
        ty = np.array([v for _, v in d["temp_series"]])
        ry = 0.06 + 0.12 * (ty - ty.min()) / max(ty.max() - ty.min(), 1.0)
        ax.plot(tx, ry, color=ink, lw=16 * s, solid_capstyle="round", zorder=14)
        ax.plot(tx, ry, color=rose, lw=10 * s, solid_capstyle="round", zorder=14)
        ax.plot(tx, ry, color=cream, lw=2 * s, solid_capstyle="round", zorder=14)

    # rám
    from matplotlib.patches import FancyBboxPatch
    ax.add_patch(FancyBboxPatch((0.02, 0.02), A - 0.04, 0.96, boxstyle="round,pad=0,rounding_size=0.04",
                                fill=False, edgecolor=ink, lw=7 * s, zorder=15))

    _outlined_texts(ax, d, s, A, big=(0.05, 0.70, 0.25, 0.40), small_x=0.04, small_w=0.30,
                    small_y=(0.60, 0.51, 0.42, 0.072), dark=ink)
    fig.savefig(path, dpi=100)
    plt.close(fig)
    _finish(path, s, mode=3, blur=0.4)


def _season(now):
    return {12: "zima", 1: "zima", 2: "zima", 3: "jaro", 4: "jaro", 5: "jaro",
            6: "leto", 7: "leto", 8: "leto"}.get(now.month, "podzim")


def render_lada(d, path, size, season=None):
    """Naivní styl à la Josef Lada: česká vesnice podle ročního období
    (chalupy s červenými střechami, kostelík s cibulkou, stromy, kouř
    z komínů, v zimě sníh a sněhulák). Kopce za vesnicí kopírují průběh
    teploty za 24 h, srážky padají v hodinách, kdy pršelo (pod +1 °C jako sníh)."""
    import random

    import numpy as np
    from matplotlib.patches import Circle, Ellipse, Polygon, Rectangle

    w, h = (int(x) for x in size.lower().split("x"))
    s = h / 600
    A = w / h
    rnd = random.Random(int(d["now"].timestamp()) // 1800 + 11)
    t_now = _data_texts(d)[0]
    season = season or _season(d["now"])
    ink = (0.15, 0.12, 0.10)
    look = {
        "zima": dict(sky=((0.62, 0.72, 0.86), (0.90, 0.92, 0.95)), hill=(0.93, 0.95, 0.98),
                     hill2=(0.82, 0.87, 0.94), tree=None, ground=(0.97, 0.98, 1.0)),
        "jaro": dict(sky=((0.50, 0.72, 0.92), (0.88, 0.94, 0.98)), hill=(0.55, 0.75, 0.35),
                     hill2=(0.45, 0.65, 0.40), tree=(0.98, 0.85, 0.90), ground=(0.62, 0.80, 0.38)),
        "leto": dict(sky=((0.35, 0.60, 0.90), (0.85, 0.92, 0.98)), hill=(0.90, 0.78, 0.30),
                     hill2=(0.35, 0.58, 0.28), tree=(0.25, 0.50, 0.22), ground=(0.40, 0.65, 0.28)),
        "podzim": dict(sky=((0.60, 0.68, 0.78), (0.92, 0.86, 0.74)), hill=(0.72, 0.58, 0.32),
                       hill2=(0.55, 0.48, 0.30), tree=(0.88, 0.52, 0.18), ground=(0.62, 0.55, 0.30)),
    }[season]

    fig, ax = _canvas(w, h)
    top, bot = np.array(look["sky"][0]), np.array(look["sky"][1])
    g = np.linspace(0, 1, 200)[:, None, None]
    ax.imshow(top * (1 - g) + bot * g, extent=(0, A, 0, 1), aspect="auto", origin="upper", zorder=0)

    # slunce / měsíc
    sun_col = (0.98, 0.90, 0.55) if season != "zima" else (0.98, 0.96, 0.85)
    ax.add_patch(Circle((A * 0.86, 0.84), 0.07, facecolor=sun_col, edgecolor=ink, lw=3 * s, zorder=1))

    # zadní kopce = průběh teploty za 24 h
    end = d["now"]
    xs = np.linspace(0, A, 300)
    if d["temp_series"]:
        tx = np.array([A * (1 - (end - t).total_seconds() / 86400) for t, _ in d["temp_series"]])
        ty = np.array([v for _, v in d["temp_series"]])
        ridge = 0.40 + 0.18 * (np.interp(xs, tx, ty) - ty.min()) / max(ty.max() - ty.min(), 1.0)
    else:
        ridge = np.full_like(xs, 0.48)
    ax.fill_between(xs, 0, ridge, facecolor=look["hill2"], edgecolor=ink, lw=3 * s, zorder=2)
    mid = 0.30 + 0.05 * np.sin(xs * 2.2 + 1)
    ax.fill_between(xs, 0, mid, facecolor=look["hill"], edgecolor=ink, lw=3 * s, zorder=3)
    front = 0.14 + 0.04 * np.sin(xs * 1.6 + 2.5)
    ax.fill_between(xs, 0, front, facecolor=look["ground"], edgecolor=ink, lw=3 * s, zorder=6)
    if season in ("leto", "podzim"):  # políčka na prostředním kopci
        for j in range(6):
            x0 = A * (0.40 + j * 0.09)
            y0 = float(np.interp(x0, xs, mid))
            ax.plot([x0, x0 + 0.06], [y0 - 0.03, y0 - 0.08], color=ink, lw=1.5 * s, alpha=0.6, zorder=4)

    def tree(x, y, sc):
        ax.add_patch(Rectangle((x - 0.008 * sc, y), 0.016 * sc, 0.06 * sc, facecolor=(0.40, 0.26, 0.16),
                               edgecolor=ink, lw=2 * s, zorder=5))
        if look["tree"] is None:  # zimní holé větve se sněhem
            for a in (-0.6, 0, 0.6):
                ax.plot([x, x + 0.04 * sc * np.sin(a)], [y + 0.05 * sc, y + 0.10 * sc], color=ink, lw=3 * s, zorder=5)
            ax.add_patch(Ellipse((x, y + 0.11 * sc), 0.08 * sc, 0.04 * sc, facecolor="white", edgecolor=ink,
                                 lw=1.5 * s, zorder=5))
        else:
            ax.add_patch(Circle((x, y + 0.10 * sc), 0.05 * sc, facecolor=look["tree"], edgecolor=ink, lw=2.5 * s, zorder=5))

    def cottage(x, y, sc):
        wall = (0.97, 0.93, 0.80)
        ax.add_patch(Rectangle((x, y), 0.10 * sc, 0.07 * sc, facecolor=wall, edgecolor=ink, lw=2.5 * s, zorder=5))
        ax.add_patch(Polygon([(x - 0.012 * sc, y + 0.07 * sc), (x + 0.05 * sc, y + 0.13 * sc),
                              (x + 0.112 * sc, y + 0.07 * sc)], facecolor=(0.78, 0.22, 0.15), edgecolor=ink,
                             lw=2.5 * s, zorder=5))
        if season == "zima":
            ax.add_patch(Polygon([(x + 0.01 * sc, y + 0.08 * sc), (x + 0.05 * sc, y + 0.125 * sc),
                                  (x + 0.09 * sc, y + 0.08 * sc)], facecolor="white", edgecolor="none", zorder=5))
        for wx in (0.015, 0.06):
            ax.add_patch(Rectangle((x + wx * sc, y + 0.02 * sc), 0.022 * sc, 0.025 * sc,
                                   facecolor=(0.98, 0.85, 0.45), edgecolor=ink, lw=1.5 * s, zorder=5))
        cx = x + 0.075 * sc
        ax.add_patch(Rectangle((cx, y + 0.09 * sc), 0.012 * sc, 0.04 * sc, facecolor=(0.70, 0.20, 0.15),
                               edgecolor=ink, lw=1.5 * s, zorder=5))
        yy = np.linspace(0, 0.10 * sc, 30)
        ax.plot(cx + 0.006 * sc + 0.012 * sc * np.sin(yy * 60 / sc), y + 0.13 * sc + yy, color=(0.55, 0.55, 0.58),
                lw=3 * s, alpha=0.7, zorder=5)

    # kostelík s cibulkou
    chx = A * 0.52
    chy = float(np.interp(chx, xs, mid)) - 0.03
    ax.add_patch(Rectangle((chx, chy), 0.10, 0.08, facecolor=(0.97, 0.93, 0.82), edgecolor=ink, lw=2.5 * s, zorder=5))
    ax.add_patch(Rectangle((chx + 0.075, chy), 0.04, 0.16, facecolor=(0.97, 0.93, 0.82), edgecolor=ink, lw=2.5 * s, zorder=5))
    ax.add_patch(Ellipse((chx + 0.095, chy + 0.18), 0.05, 0.05, facecolor=(0.30, 0.50, 0.35), edgecolor=ink, lw=2.5 * s, zorder=5))
    ax.plot([chx + 0.095, chx + 0.095], [chy + 0.205, chy + 0.25], color=ink, lw=2.5 * s, zorder=5)
    ax.plot([chx + 0.085, chx + 0.105], [chy + 0.235, chy + 0.235], color=ink, lw=2.5 * s, zorder=5)
    ax.add_patch(Polygon([(chx - 0.01, chy + 0.08), (chx + 0.04, chy + 0.12), (chx + 0.085, chy + 0.08)],
                         facecolor=(0.78, 0.22, 0.15), edgecolor=ink, lw=2.5 * s, zorder=5))

    for x, sc in [(A * 0.36, 0.9), (A * 0.66, 1.0), (A * 0.80, 0.85), (A * 0.93, 0.8)]:
        cottage(x, float(np.interp(x, xs, mid)) - 0.035, sc)
    for x, sc in [(A * 0.33, 0.9), (A * 0.47, 0.8), (A * 0.63, 0.75), (A * 0.77, 0.9), (A * 0.98, 0.8)]:
        tree(x, float(np.interp(x, xs, mid)) - 0.03, sc)

    # vpředu: v zimě sněhulák, jinak plot
    fx = A * 0.70
    fy = float(np.interp(fx, xs, front)) - 0.02
    if season == "zima":
        for r, dy in [(0.06, 0.0), (0.045, 0.09), (0.032, 0.16)]:
            ax.add_patch(Circle((fx, fy + 0.06 + dy), r, facecolor="white", edgecolor=ink, lw=3 * s, zorder=7))
        ax.add_patch(Rectangle((fx - 0.03, fy + 0.245), 0.06, 0.012, color=ink, zorder=7))
        ax.add_patch(Rectangle((fx - 0.018, fy + 0.255), 0.036, 0.04, color=ink, zorder=7))
        ax.add_patch(Polygon([(fx, fy + 0.22), (fx + 0.04, fy + 0.215), (fx, fy + 0.21)], color=(0.95, 0.50, 0.15), zorder=7))
    else:
        for j in range(12):
            x = A * 0.45 + j * 0.05
            y = float(np.interp(x, xs, front)) - 0.04
            ax.add_patch(Rectangle((x, y), 0.012, 0.07, facecolor=(0.65, 0.45, 0.25), edgecolor=ink, lw=1.5 * s, zorder=7))
        ax.plot([A * 0.45, A * 0.45 + 0.6], [float(np.interp(A * 0.45, xs, front)) + 0.0] * 2, color=ink, lw=2 * s, zorder=7)

    # srážky v hodinách, kdy pršelo (pod +1 °C sníh)
    snow = t_now < 1
    for t, mm in d["rain_series"]:
        x0 = A * (1 - (end - t).total_seconds() / 86400)
        for _ in range(int(min(mm, 10) * 20)):
            x, y = x0 + rnd.random() * A / 24, rnd.uniform(0.15, 0.98)
            if snow:
                ax.add_patch(Circle((x, y), 0.006, color="white", zorder=8))
            else:
                ax.plot([x, x - 0.006], [y, y - 0.03], color=(0.35, 0.45, 0.70), lw=2 * s, alpha=0.7, zorder=8)

    _outlined_texts(ax, d, s, A, big=(0.05, 0.71, 0.25, 0.45), small_x=0.04, small_w=0.28,
                    small_y=(0.61, 0.52, 0.43, 0.072), dark=ink)
    fig.savefig(path, dpi=100)
    plt.close(fig)
    _finish(path, s, mode=3, blur=0.3)


def render_kupka(d, path, size):
    """Orfismus à la František Kupka (Amorfa, Newtonovy kotouče): soustředné
    barevné kotouče rozdělené na výseče a svislé plochy. Teplota posouvá
    paletu od chladných modrofialových k teplým červenožlutým, svislé pruhy
    vlevo jsou hodiny posledních 24 h (výška = teplota, modrá = pršelo)."""
    import random

    import numpy as np
    from matplotlib.patches import Rectangle, Wedge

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
    _outlined_texts(ax, d, s, A)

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

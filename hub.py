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
    "set" (výchozí): dvě fotky s údaji v rohu a jedna malba z dat.
    "minimal": jedna fotka s údaji v rohu. "dashboard": tmavý dashboard s grafy."""
    style = os.environ.get("HUB_STYLE") or "set"
    if style == "dashboard":
        render_dashboard(d, path, size)
        return [path]
    if style == "minimal":
        render_photo(d, path, size, "bg.jpg", with_minmax=False)
        return [path]
    base = os.path.splitext(path)[0]
    paths = [f"{base}-1.png", f"{base}-2.png", f"{base}-3.png"]
    render_photo(d, paths[0], size, "bg.jpg", with_minmax=False)
    render_photo(d, paths[1], size, "bg2.jpg", with_minmax=True)
    render_painting(d, paths[2], size)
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


def _temp_color(t):
    """Barva oblohy podle teploty: mráz modrá, kolem nuly šedomodrá, teplo oranžová."""
    stops = [(-15, (0.16, 0.25, 0.48)), (0, (0.55, 0.65, 0.75)), (10, (0.85, 0.80, 0.62)),
             (20, (0.95, 0.70, 0.40)), (30, (0.90, 0.40, 0.25))]
    t = max(stops[0][0], min(stops[-1][0], t))
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if t <= t1:
            k = (t - t0) / (t1 - t0)
            return tuple(a + (b - a) * k for a, b in zip(c0, c1))
    return stops[-1][1]


def _paint_text(ax, text, x, y, height, color, rnd, w, h, s, max_width=0.9):
    """Text jako malba: tvar písmen vyplněný barvou a obtažený rozechvělými
    tahy štětcem. x, y = levý dolní roh v souřadnicích 0–1, height = výška."""
    import numpy as np
    from matplotlib.patches import PathPatch
    from matplotlib.textpath import TextPath
    from matplotlib.transforms import Affine2D

    tp = TextPath((0, 0), text, size=1, prop={"weight": "bold"})
    v = tp.vertices
    sc = min(height / max(v[:, 1].max() - v[:, 1].min(), 1e-6),
             max_width / max((v[:, 0].max() - v[:, 0].min()) * h / w, 1e-6))
    k = sc * (v[:, 1].max() - v[:, 1].min()) / 0.5  # menší písmo = jemnější tahy
    tr = (Affine2D().translate(-v[:, 0].min(), -v[:, 1].min())
          .scale(sc * h / w, sc).translate(x, y))
    path = tr.transform_path(tp)
    ax.add_patch(PathPatch(path, facecolor=color, edgecolor="none", alpha=0.55))
    for poly in path.to_polygons():
        poly = np.array(poly)
        for _ in range(8):
            jx = poly[:, 0] + np.array([rnd.uniform(-0.004, 0.004) * k for _ in poly])
            jy = poly[:, 1] + np.array([rnd.uniform(-0.007, 0.007) * k for _ in poly])
            ax.plot(jx, jy, color=color, lw=rnd.uniform(3, 9) * s * max(k, 0.4), alpha=0.3,
                    solid_capstyle="round")


def render_painting(d, path, size):
    """Data jako malba, bez písma: obloha v barvě podle teploty, hřeben kopců
    kopíruje průběh teploty za 24 h, déšť jsou tahy štětcem v hodinách, kdy
    pršelo, a aktuální teplota je namalovaná rozechvělými tahy."""
    import random

    import numpy as np
    from PIL import Image, ImageFilter

    w, h = (int(x) for x in size.lower().split("x"))
    dpi = 100
    s = h / 600
    rnd = random.Random(int(d["now"].timestamp()) // 1800)
    t_now = d["outdoor_temp"] if d["outdoor_temp"] is not None else 0.0
    sky = np.array(_temp_color(t_now))

    fig = plt.figure(figsize=(w / dpi, h / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # obloha: přechod a stovky průsvitných tahů štětcem
    grad = np.linspace(0, 1, 200)[:, None, None]
    top = np.clip(sky * 0.75, 0, 1)
    bottom = np.clip(sky * 1.15 + 0.05, 0, 1)
    ax.imshow(top * (1 - grad) + bottom * grad, extent=(0, 1, 0, 1), aspect="auto", origin="upper")
    for _ in range(900):
        x, y = rnd.random(), 0.35 + rnd.random() * 0.65
        c = np.clip(sky + rnd.uniform(-0.12, 0.12), 0, 1)
        ln = rnd.uniform(0.02, 0.08)
        ax.plot([x, x + ln], [y, y + rnd.uniform(-0.01, 0.01)], color=c, lw=rnd.uniform(4, 14) * s,
                alpha=0.18, solid_capstyle="round")

    # déšť: šikmé tahy nad hodinami, kdy pršelo (osa x = posledních 24 h)
    end = d["now"]
    for t, mm in d["rain_series"]:
        x0 = 1 - (end - t).total_seconds() / 86400
        for _ in range(int(min(mm, 10) * 25)):
            x, y = x0 + rnd.random() / 24, 0.4 + rnd.random() * 0.55
            ax.plot([x, x - 0.008], [y, y - 0.05], color=(0.88, 0.92, 1.0), lw=2.2 * s, alpha=0.45)

    # kopce: zadní vrstvy pro hloubku, přední hřeben = teplota za 24 h
    xs = np.linspace(0, 1, 300)
    if d["temp_series"]:
        tx = np.array([1 - (end - t).total_seconds() / 86400 for t, _ in d["temp_series"]])
        ty = np.array([v for _, v in d["temp_series"]])
        ridge = np.interp(xs, tx, ty)
        lo, hi = ty.min(), ty.max()
        ridge = 0.15 + 0.28 * (ridge - lo) / max(hi - lo, 1.0)
    else:
        ridge = np.full_like(xs, 0.25)
    for k, (shift, col) in enumerate([(0.12, (0.42, 0.50, 0.55)), (0.06, (0.30, 0.38, 0.36))]):
        back = ridge + shift + 0.03 * np.sin(xs * (7 + k * 5) + k)
        ax.fill_between(xs, 0, back, color=col, alpha=0.85)
    ax.fill_between(xs, 0, ridge, color=(0.17, 0.24, 0.20))
    for _ in range(6):
        jitter = ridge + np.array([rnd.uniform(-0.004, 0.004) for _ in xs])
        ax.plot(xs, jitter, color=(0.10, 0.15, 0.12), lw=rnd.uniform(2, 5) * s, alpha=0.4)

    # tahy štětcem i přes kopce, ať nejsou ploché
    for _ in range(1400):
        x = rnd.random()
        top_y = float(np.interp(x, xs, ridge))
        y = rnd.random() * top_y
        g = rnd.uniform(-0.05, 0.06)
        ax.plot([x, x + rnd.uniform(0.01, 0.04)], [y, y + rnd.uniform(-0.01, 0.01)],
                color=(0.17 + g, 0.25 + g * 1.4, 0.19 + g), lw=rnd.uniform(4, 12) * s, alpha=0.25,
                solid_capstyle="round")

    # slunce/měsíc nad koncem hřebene = teď
    from matplotlib.patches import Ellipse
    for k in range(5):
        ax.add_patch(Ellipse((0.88 + rnd.uniform(-0.003, 0.003), min(0.9, ridge[-1] + 0.25)),
                             0.06 * h / w * (1 + k * 0.15), 0.06 * (1 + k * 0.15),
                             color=(1.0, 0.93, 0.75), alpha=0.7 if k == 0 else 0.07))

    # údaje přes celou obrazovku, namalované štětcem (levý dolní roh nechává volný
    # pro hodiny Hubu)
    temps = [v for _, v in d["temp_series"]]
    rain_total = sum(v for _, v in d["rain_series"])
    _paint_text(ax, f"{fmt(t_now)}°", 0.05, 0.45, 0.48, (1.0, 0.96, 0.88), rnd, w, h, s, max_width=0.88)
    if temps:
        _paint_text(ax, f"{fmt(min(temps))}° / {fmt(max(temps))}°", 0.50, 0.24, 0.13,
                    (0.95, 0.92, 0.85), rnd, w, h, s, max_width=0.45)
    _paint_text(ax, f"{fmt(rain_total)} mm", 0.50, 0.06, 0.13, (0.80, 0.88, 1.0), rnd, w, h, s,
                max_width=0.45)

    fig.savefig(path, dpi=dpi)
    plt.close(fig)

    # „olejomalba“: módový filtr slije barvy do skvrn, jemné rozmazání
    img = Image.open(path).convert("RGB")
    img = img.filter(ImageFilter.ModeFilter(size=int(5 * s))).filter(ImageFilter.GaussianBlur(0.5 * s))
    img.save(path)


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
        upload([_here("bg.jpg"), _here("bg2.jpg")], os.environ.get("GPHOTOS_ALBUM") or "Netatmo Hub")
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

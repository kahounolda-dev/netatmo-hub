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
    """Styl podle HUB_STYLE: "photo" (výchozí) nebo "dashboard"."""
    style = os.environ.get("HUB_STYLE") or "photo"
    if style == "dashboard":
        return render_dashboard(d, path, size)
    return render_photo(d, path, size, minimal=(style == "minimal"))


def render_photo(d, path, size, minimal=False):
    """Údaje přes skutečnou fotografii. Fotorámeček Google Fotek vyřazuje
    obrázky, které vypadají jako dokument nebo snímek obrazovky, proto co
    nejméně textu a žádné osy."""
    import matplotlib.patheffects as pe
    from PIL import Image

    w, h = (int(x) for x in size.lower().split("x"))
    dpi = 100
    s = h / 600
    bg = Image.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "bg.jpg")).convert("RGB")
    # oříznout na poměr displeje a zmenšit
    bw, bh = bg.size
    if bw / bh > w / h:
        nw = int(bh * w / h)
        bg = bg.crop(((bw - nw) // 2, 0, (bw + nw) // 2, bh))
    else:
        nh = int(bw * h / w)
        bg = bg.crop((0, (bh - nh) // 2, bw, (bh + nh) // 2))
    bg = bg.resize((w, h), Image.LANCZOS)

    fig = plt.figure(figsize=(w / dpi, h / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.imshow(bg, extent=(0, 1, 0, 1), aspect="auto")
    # jemné ztmavení vlevo nahoře kvůli čitelnosti
    grad = [[(0, 0, 0, max(0.0, 0.6 - 0.75 * i / 99)) for i in range(100)]]
    ax.imshow(grad, extent=(0, 1, 0, 1), aspect="auto")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    shadow = [pe.withStroke(linewidth=4 * s, foreground=(0, 0, 0, 0.45))]
    if minimal:
        # jen jedno malé číslo v pravém horním rohu (test filtru fotorámečku)
        fig.text(0.96, 0.90, f"{fmt(d['outdoor_temp'])}°", color="white", fontsize=36 * s,
                 ha="right", path_effects=shadow)
        if os.environ.get("HUB_RAIN_LINE", "1") == "1":
            rain_total = sum(v for _, v in d["rain_series"])
            fig.text(0.96, 0.84, f"{fmt(rain_total)} mm", color="white", fontsize=22 * s,
                     ha="right", path_effects=shadow)
        fig.savefig(path, dpi=dpi)
        plt.close(fig)
        return
    temps = [v for _, v in d["temp_series"]]
    rain_total = sum(v for _, v in d["rain_series"])
    temp = fmt(d["outdoor_temp"])
    fig.text(0.05, 0.62, f"{temp}°", color="white", fontweight="bold",
             fontsize={3: 130, 4: 110}.get(len(temp), 90) * s, path_effects=shadow)
    if temps:
        fig.text(0.055, 0.54, f"{fmt(min(temps))}° / {fmt(max(temps))}°", color="white",
                 fontsize=24 * s, path_effects=shadow)
    fig.text(0.055, 0.45, f"☂ {fmt(rain_total)} mm za 24 h", color="white",
             fontsize=24 * s, path_effects=shadow)
    at = d["outdoor_at"] or d["now"]
    fig.text(0.96, 0.94, f"{at:%H:%M}", color="white", fontsize=14 * s, ha="right", path_effects=shadow)

    fig.savefig(path, dpi=dpi)
    plt.close(fig)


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


def as_photos(src_path, copies):
    """Uloží obrázek jako `copies` JPG s EXIF jako z fotoaparátu.
    Fotorámeček Google Fotek vynechává obrázky, které vypadají jako snímky
    obrazovky, a s jedinou fotkou v albu ukazuje náhodné obrázky; kopie se
    liší jen v EXIF (čas, ImageUniqueID), aby je Fotky nesloučily."""
    from PIL import Image

    img = Image.open(src_path).convert("RGB")
    base = os.path.splitext(src_path)[0]
    now = datetime.now(TZ)
    paths = []
    for i in range(copies):
        t = (now + timedelta(seconds=i)).strftime("%Y:%m:%d %H:%M:%S")
        exif = Image.Exif()
        exif[0x010F] = "Netatmo"          # Make
        exif[0x0110] = "Weather Station"  # Model
        exif[0x0132] = t                  # DateTime
        sub = exif.get_ifd(0x8769)
        sub[0x9003] = t                   # DateTimeOriginal
        sub[0xA420] = f"{now:%Y%m%d%H%M%S}{i:02d}".ljust(32, "0")  # ImageUniqueID
        path = f"{base}-{i + 1}.jpg"
        img.save(path, "JPEG", quality=92, exif=exif)
        paths.append(path)
    return paths


def upload(path, title, copies=2):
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
    for i, jpg in enumerate(as_photos(path, copies)):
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

    # v albu nechat jen nově nahrané kopie (z knihovny Fotek API mazat neumí)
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
    size = os.environ.get("HUB_SIZE") or "1024x600"

    if args.demo:
        render(demo(), args.demo, size)
        return

    if args.plain_test:
        upload(os.path.join(os.path.dirname(os.path.abspath(__file__)), "bg.jpg"), os.environ.get("GPHOTOS_ALBUM") or "Netatmo Hub")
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
    render(data, args.out, size)
    if args.no_upload:
        print(f"vykresleno do {args.out}, upload vypnutý")
        return
    upload(args.out, os.environ.get("GPHOTOS_ALBUM") or "Netatmo Hub")


if __name__ == "__main__":
    sys.exit(main())

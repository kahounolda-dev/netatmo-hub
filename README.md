# Netatmo → Nest Hub

Každých 30 minut GitHub Action [`.github/workflows/netatmo-hub.yml`](.github/workflows/netatmo-hub.yml) (každý běh si po 30 minutách spustí další, cron je jen záloha) stáhne data z meteostanice Netatmo, vykreslí obrázky (venkovní teplota, min/max a srážky za posledních 24 h, teplota doma) a nahraje je do alba **Netatmo Hub** v Google Fotkách. V albu nechává jen aktuální sadu obrázků.

## Soubory

- `hub.py` — stažení dat, vykreslení, upload. `python hub.py --demo out.png` vykreslí náhled z vymyšlených dat bez přístupu k API.
- `requirements.txt` — závislosti (matplotlib, requests)

## Jednorázové nastavení

Hodnoty se zadávají do tohohle repa: **Settings → Secrets and variables → Actions → New repository secret**. Dokud nejsou vyplněné Netatmo secrets, Action se jen přeskočí. Bez Google secrets obrázek jen vykreslí a uloží jako artefakt běhu (Actions → konkrétní běh → Artifacts → hub), do Fotek nic nenahraje.

### 1. Netatmo

1. Na <https://dev.netatmo.com> → *My apps* → *Create* (název třeba „Nest Hub dashboard“, popis libovolný).
2. Na stránce aplikace v sekci *Token generator* zvolit scope `read_station` → *Generate token* → potvrdit.
3. Secrets: `NETATMO_CLIENT_ID`, `NETATMO_CLIENT_SECRET`, `NETATMO_REFRESH_TOKEN`.

Netatmo refresh token při každém použití rotuje; aktuální se drží v šifrované cache Actions (`state.enc`, klíčem je client secret). Kdyby se cache ztratila a běh padal na autorizaci, stačí vygenerovat nový token a přepsat `NETATMO_REFRESH_TOKEN`.

### 2. Google Fotky

1. <https://console.cloud.google.com> → nový projekt (např. „netatmo-hub“) → *APIs & Services → Library* → zapnout **Photos Library API**.
2. *OAuth consent screen*: typ External, vyplnit název a e-mail, přidat se jako test user. Pak **Publish app → In production** (jinak refresh token po 7 dnech vyprší; ověření od Googlu pro vlastní použití není potřeba, při přihlášení jen proklikat varování „neověřená aplikace“).
3. *Credentials → Create credentials → OAuth client ID*, typ **Web application**, Authorized redirect URI `https://developers.google.com/oauthplayground`.
4. Na <https://developers.google.com/oauthplayground> → ozubené kolečko → *Use your own OAuth credentials* → vložit client ID a secret. Do pole scopes vložit
   `https://www.googleapis.com/auth/photoslibrary.appendonly https://www.googleapis.com/auth/photoslibrary.readonly.appcreateddata https://www.googleapis.com/auth/photoslibrary.edit.appcreateddata`
   → *Authorize APIs* → přihlásit se → *Exchange authorization code for tokens* → zkopírovat **Refresh token**.
5. Secrets: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`.

### 3. Spuštění a Nest Hub

1. *Actions → Netatmo -> Nest Hub → Run workflow* (první běh založí album „Netatmo Hub“).
2. V aplikaci Google Home: Nest Hub → *Nastavení zařízení → Fotorámeček → Google Fotky* → vybrat album **Netatmo Hub**.
3. Volitelně repository *variable* `HUB_SIZE` (výchozí `1280x750`, menší soubory; obrázky s rozlišením 1024×600 fotorámeček vyřazoval).

## Omezení

- **Google Fotky přes API neumí mazat**: starší obrázky se jen odebírají z alba, v knihovně zůstávají (3 obrázky každých 30 min ≈ 144 denně). Občas je smazat ručně: photos.google.com → hledat `netatmo` → vybrat první, Shift+klik na poslední → Smazat → vysypat koš. Proto se nahrává do samostatného Google účtu, jehož album je sdílené do hlavního účtu – fotky se hromadí jen v něm (úklid tam, limit 15 GB).

- Výchozí styl `set` (proměnná `HUB_STYLE`) nahrává tři obrazy z dat. **Lada**: česká vesnice podle ročního období (v zimě sníh a sněhulák), kopce za vesnicí = průběh teploty za 24 h, déšť/sníh v hodinách, kdy pršelo. **Mucha**: dívka s vlasy z kudrlinek před svatozáří (barva od holubí modři ke zlaté podle teploty) s věncem 24 hodinových kroužků (modrý = pršelo), průběh teploty jako stuha. **Kupka**: barevné kotouče, vnější prstenec = 24 hodin jako ciferník (tloušťka = teplota, modrá = pršelo), svislé pruhy vlevo = totéž jako sloupce. Údaje jsou všude světlé s tmavým obrysem přes rušnou scénu: tmavý text na klidném světlém podkladu (Mondrian, první Mucha, dashboard) fotorámeček vyřazuje jako dokument. S jedinou fotkou v albu ukazuje Hub náhodné obrázky. `minimal` = fotka `bg.jpg` (Andrew Ridley, Unsplash) s údaji v rohu, `dashboard` = původní tmavý dashboard.

- Do Fotek se nahrává JPG s EXIF (Make/Model/datum pořízení).

- Nest Hub ve fotorámečku kreslí vlevo dole hodiny, datum a počasí; rozvržení obrázku tenhle roh nechává prázdný.

- Hub si album obnovuje s prodlevou, obrázek na displeji tak může být starší než poslední běh. Čas aktualizace je vpravo dole.
- Repo je veřejné, takže GitHub Actions běží bez limitu minut (soukromé repo má jen 2000 min/měsíc, na řetěz běhů s čekáním by nestačilo). Secrets zůstávají skryté; artefakty běhů (obrázky) jsou 2 dny veřejně ke stažení.

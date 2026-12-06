"""Pubblica su Instagram i contenuti del Calendario Notion "IG Calendario Editoriale FTE" arrivati all'orario.
Gira su GitHub Actions ogni 10 minuti. Le chiavi arrivano dalle variabili d'ambiente (GitHub Secrets).

INDIPENDENTE DA FACEBOOK: legge solo il calendario di Instagram, usa solo la chiave INSTAGRAM_ACCESS_TOKEN
e spunta solo "Pubblicato su Instagram". Non pubblica mai altrove.

Pubblica un contenuto solo se: casella "Pubblica su Instagram" spuntata, "Contenuto approvato" + "File approvati"
(+ "Didascalia approvata" per reel e caroselli), "Pubblicato su Instagram" vuota, data/ora passata da non più di
FINESTRA_ORE. Poi spunta la casella, mette il link e lo stato "Pubblicato".
Con DRY_RUN=1 controlla tutto (anche che i file siano raggiungibili) ma non pubblica nulla."""
import datetime as dt, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request

FINESTRA_ORE = 3
CALENDARIO = "42b00e43-cd74-8185-b627-000b191a7add"
GRAPH = "https://graph.facebook.com/v27.0"  # reel di prova (trial_params) richiede una versione recente
PROVA_MODI = {"Automatica": "SS_PERFORMANCE", "Manuale": "MANUAL"}  # se vuota: Manuale (Max, 04/12)
MAX_CAPTION, MAX_HASHTAG = 2200, 30
IMG_OK, VID_OK = (".jpg", ".jpeg"), (".mp4", ".mov")


def carica_chiavi_locali():
    """Solo per le prove sul computer di Max: se mancano le variabili, legge il file delle chiavi."""
    if os.environ.get("INSTAGRAM_ACCESS_TOKEN"):
        return
    f = os.path.expanduser(r"~\.fte-automazione\chiavi.env")
    if os.path.exists(f):
        for riga in open(f, encoding="utf-8"):
            riga = riga.strip()
            if riga and not riga.startswith("#") and "=" in riga:
                k, v = riga.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


carica_chiavi_locali()
E = os.environ
for _k in ("INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_USER_ID", "NOTION_TOKEN"):
    if _k in E:  # toglie spazi, a capo e virgolette finiti per sbaglio nei secret
        E[_k] = "".join(E[_k].split()).strip("\"'")
print("Lunghezze chiavi (non i valori): token Instagram", len(E.get("INSTAGRAM_ACCESS_TOKEN", "")),
      "| id Instagram", len(E.get("INSTAGRAM_USER_ID", "")), "| Notion", len(E.get("NOTION_TOKEN", "")))
DRY = E.get("DRY_RUN") == "1"


def http(method, url, headers=None, data=None, timeout=90):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=data)
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        # il testo dell'errore non deve contenere chiavi: mostriamo solo l'indirizzo senza parametri
        raise RuntimeError(f"{method} {url.split('?')[0]} -> {e.code}: {e.read().decode()[:400]}")


def notion(method, path, body=None):
    r = http(method, "https://api.notion.com/v1/" + path,
             {"Authorization": "Bearer " + E["NOTION_TOKEN"], "Notion-Version": "2025-09-03",
              "Content-Type": "application/json"},
             json.dumps(body).encode() if body is not None else None)
    return json.load(r)


def graph(method, path, **par):
    par["access_token"] = E["INSTAGRAM_ACCESS_TOKEN"]
    dati = urllib.parse.urlencode(par).encode()
    if method == "GET":
        return json.load(http("GET", f"{GRAPH}/{path}?{dati.decode()}"))
    return json.load(http("POST", f"{GRAPH}/{path}", {"Content-Type": "application/x-www-form-urlencoded"}, dati))


def testo(p):
    return "".join(x["plain_text"] for x in p[p["type"]])


def casella(p, nome):
    return bool(p.get(nome, {}).get("checkbox"))


def estensione(url):
    return os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()


def controlla_didascalia(c):
    """Restituisce il motivo per cui la didascalia non si può pubblicare, o None."""
    if len(c) > MAX_CAPTION:
        return f"didascalia di {len(c)} caratteri (massimo {MAX_CAPTION})"
    if len(re.findall(r"#\w+", c)) > MAX_HASHTAG:
        return f"più di {MAX_HASHTAG} hashtag"
    if "(MAX:" in c or "==" in c:
        return "ci sono ancora note o evidenziature di Max (MAX: / ==)"
    return None


def file_raggiungibile(url):
    """Controllo a secco: il file risponde? Chiede solo il primo byte."""
    r = http("GET", url, {"Range": "bytes=0-0"}, timeout=60)
    return r.headers.get("Content-Type", "?")


def aspetta(container_id, minuti=6):
    fine = time.time() + minuti * 60
    while time.time() < fine:
        s = graph("GET", container_id, fields="status_code,status")
        if s.get("status_code") == "FINISHED":
            return
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram non ha accettato il file: {s.get('status_code')} {s.get('status', '')}")
        time.sleep(6)
    raise RuntimeError("Instagram non ha finito di elaborare il file in tempo")


class StorieParziali(Exception):
    def __init__(self, fatte, totali, causa):
        super().__init__(f"pubblicate {fatte} storie su {totali}: {causa}")
        self.fatte, self.totali = fatte, totali


def strategia_prova(p):
    """Se la riga è un reel di prova, restituisce 'SS_PERFORMANCE' o 'MANUAL'; altrimenti None."""
    if not casella(p, "Reel di prova"):
        return None
    modo = (p.get("Modalità prova", {}).get("select") or {}).get("name", "Manuale")
    return PROVA_MODI.get(modo, "MANUAL")


def copertina(p):
    """URL della copertina del reel (campo Copertina), o None se non c'è."""
    f = p.get("Copertina", {}).get("files") or []
    return (f[0].get("file") or f[0].get("external"))["url"] if f else None


def pubblica_contenuto(formato, urls, didascalia, prova=None, cover=None):
    ig = E["INSTAGRAM_USER_ID"]
    if formato == "Reel":
        extra = {"trial_params": json.dumps({"graduation_strategy": prova})} if prova else {}
        if cover:
            extra["cover_url"] = cover  # se manca, Instagram sceglie un fotogramma
        c = graph("POST", f"{ig}/media", media_type="REELS", video_url=urls[0], caption=didascalia,
                  share_to_feed="true", **extra)["id"]
    elif formato == "Storia":
        # più file = più storie, una dopo l'altra nell'ordine del campo File
        fatte = 0
        for u in urls:
            try:
                chiave = "video_url" if estensione(u) in VID_OK else "image_url"
                s = graph("POST", f"{ig}/media", media_type="STORIES", **{chiave: u})["id"]
                aspetta(s)
                graph("POST", f"{ig}/media_publish", creation_id=s)
                fatte += 1
            except Exception as e:
                raise StorieParziali(fatte, len(urls), e)
        return f"{fatte} storie", None
    else:  # Carosello
        figli = []
        for u in urls:
            figli.append(graph("POST", f"{ig}/media", image_url=u, is_carousel_item="true")["id"])
        for f in figli:
            aspetta(f)
        c = graph("POST", f"{ig}/media", media_type="CAROUSEL", children=",".join(figli), caption=didascalia)["id"]
    aspetta(c)
    media = graph("POST", f"{ig}/media_publish", creation_id=c)["id"]
    link = graph("GET", media, fields="permalink").get("permalink")
    return media, link


def problemi(formato, p, file_urls):
    """Elenco dei motivi per cui il contenuto non si può pubblicare (vuoto = tutto a posto)."""
    m = []
    if casella(p, "Reel di prova") and formato != "Reel":
        m.append("la prova esiste solo per i reel (togli la casella \"Reel di prova\")")
    cov = copertina(p)
    if cov:
        if formato != "Reel":
            m.append("la copertina esiste solo per i reel (svuota il campo \"Copertina\")")
        elif estensione(cov) not in IMG_OK:
            m.append("la copertina deve essere un file .jpg")
        elif not casella(p, "Copertina approvata"):
            m.append("la copertina c'è ma non è approvata (spunta \"Copertina approvata\", oppure svuota il campo Copertina)")
    if not file_urls:
        return m + ["manca il file"]
    if formato == "Reel":
        if len(file_urls) != 1 or estensione(file_urls[0]) not in VID_OK:
            m.append("il reel vuole un solo file video .mp4 o .mov")
    elif formato == "Storia":
        if any(estensione(u) not in IMG_OK + VID_OK for u in file_urls):
            m.append("le storie vogliono file .jpg, .mp4 o .mov (ogni file è una storia, nell'ordine del campo File)")
    elif formato == "Carosello":
        if not 2 <= len(file_urls) <= 10:
            m.append(f"il carosello vuole da 2 a 10 immagini (ce ne sono {len(file_urls)}): "
                     "l'API di Instagram non accetta più di 10 slide, anche se l'app ne permette 20")
        if any(estensione(u) not in IMG_OK for u in file_urls):
            m.append("le slide del carosello devono essere .jpg")
    else:
        m.append("manca il formato (Reel, Carosello, Storia)")
    if formato != "Storia":
        d = testo(p["Didascalia corretta"]).strip()
        if not d:
            m.append("manca la didascalia corretta")
        else:
            x = controlla_didascalia(d)
            if x:
                m.append(x)
    return m


def main():
    ora = dt.datetime.now(dt.timezone.utc)
    da = ora - dt.timedelta(hours=FINESTRA_ORE)
    filtro = {"and": [
        {"property": "Pubblica su Instagram", "checkbox": {"equals": True}},
        {"property": "Contenuto approvato", "checkbox": {"equals": True}},
        {"property": "File approvati", "checkbox": {"equals": True}},
        {"property": "Pubblicato su Instagram", "checkbox": {"equals": False}},
        {"property": "Data pubblicazione", "date": {"on_or_after": da.date().isoformat()}},
        {"property": "Data pubblicazione", "date": {"on_or_before": ora.date().isoformat()}}]}
    righe = notion("POST", f"data_sources/{CALENDARIO}/query", {"filter": filtro, "page_size": 50})["results"]
    dovuti = []
    for r in righe:
        d = r["properties"]["Data pubblicazione"]["date"]
        if not d or "T" not in d["start"]:
            continue  # senza orario non si può sapere quando
        quando = dt.datetime.fromisoformat(d["start"].replace("Z", "+00:00"))
        if da <= quando <= ora:
            dovuti.append((quando, r))
    dovuti.sort(key=lambda x: x[0])
    print(f"{len(dovuti)} contenuti da pubblicare su Instagram ora ({ora.isoformat(timespec='minutes')})"
          + (" [PROVA, non pubblico]" if DRY else ""))
    errori = 0
    for quando, r in dovuti:
        p = r["properties"]
        formato = (p["Formato"]["select"] or {}).get("name", "")
        titolo = f"{formato or 'contenuto'} del {quando:%d/%m %H:%M} (riga {r['id'][:8]})"  # mai il titolo vero nei log: il repository è pubblico
        if formato != "Storia" and not casella(p, "Didascalia approvata"):
            print("SALTATO (didascalia non approvata):", titolo); continue
        urls = [(f.get("file") or f.get("external"))["url"] for f in p["File"]["files"]]
        m = problemi(formato, p, urls)
        if m:
            print("SALTATO:", titolo, "->", "; ".join(m)); errori += 1; continue
        didascalia = "" if formato == "Storia" else testo(p["Didascalia corretta"]).strip()
        prova = strategia_prova(p)
        cover = copertina(p) if formato == "Reel" else None
        etichetta = (f" | REEL DI PROVA ({prova})" if prova else "") + (" | con copertina" if cover else " | copertina di Instagram")
        if DRY:
            tipi = [file_raggiungibile(u) for u in urls + ([cover] if cover else [])]
            print(f"PROVA OK, pubblicherei: {titolo} | {formato}{etichetta} | {quando.isoformat()} | "
                  f"{len(didascalia)} caratteri | file: {tipi}")
            continue
        try:
            media, link = pubblica_contenuto(formato, urls, didascalia, prova, cover)
        except StorieParziali as e:
            # alcune storie sono uscite: si spunta comunque, altrimenti al giro dopo uscirebbero doppie
            print("ERRORE PARZIALE su", titolo, ":", e); errori += 1
            if e.fatte:
                notion("PATCH", "pages/" + r["id"], {"properties": {
                    "Pubblicato su Instagram": {"checkbox": True},
                    "Note": {"rich_text": [{"text": {"content": f"Uscite {e.fatte} storie su {e.totali}. Le altre vanno pubblicate a mano."}}]}}})
            continue
        except Exception as e:
            print("ERRORE su", titolo, ":", e); errori += 1; continue
        try:
            props = {"Pubblicato su Instagram": {"checkbox": True},
                     "Stato": {"select": {"name": "📤 Pubblicato"}}}
            if link:
                props["Link"] = {"url": link}
            notion("PATCH", "pages/" + r["id"], {"properties": props})
        except Exception as e:
            print("ATTENZIONE: pubblicato ma non spuntato in Notion, spuntare a mano per evitare doppioni:", titolo, e)
            errori += 1
        print("Pubblicato:", titolo, link, f"(come reel di prova, modalità {prova})" if prova else "")
    if errori:
        sys.exit(1)


main()

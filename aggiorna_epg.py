import gzip
import re
import copy
import urllib.request
import xml.etree.ElementTree as ET

M3U = "https://iptv-org.github.io/iptv/countries/it.m3u"
EPG = "https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz"

def download(url, timeout=120):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def normalize(s):
    s = re.sub(r"@(SD|HD|FHD|UHD|4K)$", "", s, flags=re.I)
    return re.sub(r"[^a-z0-9]", "", s.lower())

playlist = download(M3U).decode("utf-8")
ids = sorted(set(re.findall(r'tvg-id="([^"]+)"', playlist)))

source = ET.fromstring(gzip.decompress(download(EPG)))
index = {}

for channel in source.findall("channel"):
    index.setdefault(normalize(channel.get("id")), []).append(channel)

result = ET.Element("tv")
mapping = {}

for target in ids:
    matches = index.get(normalize(target), [])
    if len(matches) != 1:
        continue
    channel = copy.deepcopy(matches[0])
    original = channel.get("id")
    channel.set("id", target)
    result.append(channel)
    mapping.setdefault(original, []).append(target)

count = 0

for programme in source.findall("programme"):
    for target in mapping.get(programme.get("channel"), []):
        item = copy.deepcopy(programme)
        item.set("channel", target)
        result.append(item)
        count += 1

if count < 1000:
    raise RuntimeError("EPG incompleta")


# Integrazione mirata: gli ID sono quelli della playlist locale di Kodi.
# Non modificare la playlist o il database PVR: la guida si adatta a loro.
import io
import json
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from urllib.parse import urlencode

TARGETS = {
    "LA7.it@HD": ("LA7",),
    "TV8.it@SD": ("TV8",),
    "TV2000.it@SD": ("TV2000",),
    "PadrePioTV.it@SD": ("Padre Pio TV",),
    "ZonaDAZN.it@SD": ("Zona DAZN",),
    "TelepaceTrento.it@SD": ("Telepace Trento",),
}
for n in (1, 2, 3, 4):
    TARGETS[f"Telepace{n}.it@SD"] = (f"Telepace {n}",)
for n in (1, 2, 4, 5, 10, 16, 18):
    TARGETS[f"SkyPrimafila{n}.it@SD"] = (f"Sky Primafila {n}", f"Primafila {n}")

NOW = datetime.now(timezone.utc)

def epg_key(value):
    # No corrispondenze parziali: TV8 +1, LA7d, Telepace generica,
    # DAZN 2 e altri multiplex non sono lo stesso canale.
    value = re.sub(r"@(SD|HD|FHD|UHD|4K)$", "", value or "", flags=re.I)
    value = re.sub(r"\.it$", "", value, flags=re.I)
    value = re.sub(r"[\s._-]*(?:FHD|FULL HD|HD|SD|UHD|4K)$", "", value, flags=re.I)
    return re.sub(r"[\s._-]+", "", value).casefold()

ALIASES = {epg_key(name): target for target, names in TARGETS.items()
           for name in (target, *names)}

def time_xml(value):
    try:
        # XMLTV: se manca il fuso, lo standard assume UTC.
        value = (value or "").strip()
        if len(value) == 14:
            value += " +0000"
        return datetime.strptime(value, "%Y%m%d%H%M%S %z")
    except ValueError:
        return None

def valid_programmes(items):
    valid = {}
    for p in items:
        start, stop = time_xml(p.get("start")), time_xml(p.get("stop"))
        if start is None or stop is None or stop <= start or stop <= NOW:
            continue
        if start > NOW + timedelta(days=14):
            continue
        if not (p.findtext("title") or "").strip():
            continue
        valid[(start, stop)] = p
    return [p for _, p in sorted(valid.items())]

def quality(items):
    if not items:
        return (0, 0, 0, 0)
    intervals = [(max(NOW, time_xml(p.get("start"))), time_xml(p.get("stop"))) for p in items]
    # Preferisci una guida che copra l'orario attuale e più tempo reale.
    current = any(a <= NOW < b for a, b in intervals)
    coverage = 0
    last = NOW
    for a, b in sorted(intervals):
        if b > max(a, last):
            coverage += (b - max(a, last)).total_seconds()
        last = max(last, b)
    return (int(current), coverage, len(items), last.timestamp())

def extract_candidates(raw):
    # Gestione streaming: EPG Italia può espandersi a molte decine di MB.
    fp = io.BytesIO(raw)
    stream = gzip.GzipFile(fileobj=fp) if raw.startswith(b"\x1f\x8b") else fp
    channels = {}
    programmes = defaultdict(list)
    candidates = defaultdict(list)
    parser = ET.iterparse(stream, events=("start", "end"))
    _, root = next(parser)
    if root.tag != "tv":
        raise ValueError("Non e' XMLTV")
    for event, elem in parser:
        if event != "end":
            continue
        if elem.tag == "channel":
            ident = elem.get("id", "")
            matches = {ALIASES[k] for k in
                       [epg_key(ident)] + [epg_key(n.text) for n in elem.findall("display-name")]
                       if k in ALIASES}
            # Non fidarsi di display-name incoerenti con l'ID.
            if len(matches) == 1 and ident:
                channels[ident] = (matches.pop(), copy.deepcopy(elem))
            root.clear()
        elif elem.tag == "programme":
            ident = elem.get("channel")
            if ident in channels:
                programmes[ident].append(copy.deepcopy(elem))
            root.clear()
    for ident, (target, channel) in channels.items():
        items = valid_programmes(programmes[ident])
        if items:
            candidates[target].append((channel, items))
    return candidates

def sky_candidates():
    # API pubblica della guida Sky. Non si presume che un canale sia
    # disponibile: viene risolto dal catalogo DTH ad ogni aggiornamento.
    catalogue = json.loads(download("https://apid.sky.it/gtv/v1/channels?env=DTH", timeout=25))
    matched = defaultdict(list)
    for channel in catalogue.get("channels", []):
        name = channel.get("name", "")
        key = epg_key(name)
        target = ALIASES.get(key)
        # Nel catalogo satellitare DAZN 1 (214) è Zona DAZN.
        if key == "dazn1" and channel.get("number") == 214:
            target = "ZonaDAZN.it@SD"
        if target and channel.get("id"):
            matched[target].append(channel)
    found = defaultdict(list)
    for target, channels in matched.items():
        if target not in ("LA7.it@HD", "TV8.it@SD", "TV2000.it@SD", "ZonaDAZN.it@SD") and not target.startswith("SkyPrimafila"):
            continue
        for channel in channels:
            try:
                begin = NOW.date().isoformat()
                end = (NOW.date() + timedelta(days=4)).isoformat()
                query = urlencode({"from": begin + "T00:00:00Z", "to": end + "T00:00:00Z",
                                   "pageSize": 999, "pageNum": 0, "env": "DTH",
                                   "channels": channel["id"]})
                data = json.loads(download("https://apid.sky.it/gtv/v1/events?" + query, timeout=25))
                node = ET.Element("channel", id=target)
                ET.SubElement(node, "display-name").text = TARGETS[target][0]
                items = []
                for item in data.get("events", []):
                    if str(item.get("channel", {}).get("id")) != str(channel["id"]):
                        continue
                    title = item.get("eventTitle")
                    if not title:
                        continue
                    try:
                        start = datetime.fromisoformat(item["starttime"].replace("Z", "+00:00"))
                        stop = datetime.fromisoformat(item["endtime"].replace("Z", "+00:00"))
                        if start.tzinfo is None or stop.tzinfo is None:
                            continue
                    except (KeyError, ValueError, TypeError):
                        continue
                    p = ET.Element("programme", channel=target,
                                   start=start.strftime("%Y%m%d%H%M%S %z"),
                                   stop=stop.strftime("%Y%m%d%H%M%S %z"))
                    ET.SubElement(p, "title", lang="it").text = title
                    items.append(p)
                items = valid_programmes(items)
                if items:
                    found[target].append((node, items))
            except Exception as exc:
                print("Sky: fonte non disponibile per", target, type(exc).__name__)
    return found

def integrate(result, primary):
    base_programmes = defaultdict(list)
    for p in result.findall("programme"):
        if p.get("channel") in TARGETS:
            base_programmes[p.get("channel")].append(p)
    existing = {c.get("id"): c for c in result.findall("channel")}
    missing = {t for t in TARGETS if not valid_programmes(base_programmes[t])}
    candidates = defaultdict(list)
    # La fonte originale viene riusata anche quando il vecchio algoritmo
    # non riesce a risolvere un ID univoco.
    raw = ET.tostring(primary, encoding="utf-8")
    for target, options in extract_candidates(raw).items():
        candidates[target].extend(("EPG originale", c, p) for c, p in options)
    for name, url in [
        ("EPG Italia", "https://www.epgitalia.tv/gzip"),
        ("TVIT", "https://tvit.leicaflorianrobert.dev/epg/list.xml"),
    ]:
        if not missing:
            break
        try:
            for target, options in extract_candidates(download(url, timeout=45)).items():
                candidates[target].extend((name, c, p) for c, p in options)
        except Exception as exc:
            print("Fonte aggiuntiva non disponibile:", name, type(exc).__name__)
    if missing:
        try:
            for target, options in sky_candidates().items():
                candidates[target].extend(("Guida Sky", c, p) for c, p in options)
        except Exception as exc:
            print("Guida Sky non disponibile:", type(exc).__name__)
    for target in TARGETS:
        current = valid_programmes(base_programmes[target])
        if current:
            print("MANTENUTO", target, len(current), "programmi futuri")
            continue
        options = candidates[target]
        if not options:
            print("NON DISPONIBILE", target)
            continue
        name, channel, items = max(options, key=lambda x: quality(x[2]))
        if target not in existing:
            # Non importare loghi da terze fonti: quelli della playlist restano.
            channel = ET.Element("channel", id=target)
            ET.SubElement(channel, "display-name").text = TARGETS[target][0]
            existing[target] = channel
            result.append(channel)
        for p in base_programmes[target]:
            result.remove(p)
        for p in items:
            p = copy.deepcopy(p)
            p.set("channel", target)
            result.append(p)
        print("INTEGRATO", target, len(items), "programmi futuri da", name)

integrate(result, source)
# XMLTV richiede i nodi channel prima dei nodi programme.
result[:] = result.findall("channel") + result.findall("programme")
count = len(result.findall("programme"))

ET.ElementTree(result).write(
    "epg-kodi.xml",
    encoding="utf-8",
    xml_declaration=True
)

print("Canali associati:", len(result.findall("channel")))
print("Programmi:", count)

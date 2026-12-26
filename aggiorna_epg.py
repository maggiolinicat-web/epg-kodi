import gzip
import re
import copy
import urllib.request
import xml.etree.ElementTree as ET

M3U = "https://iptv-org.github.io/iptv/countries/it.m3u"
EPG = "https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz"

def download(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=120) as r:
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

ET.ElementTree(result).write(
    "epg-kodi.xml",
    encoding="utf-8",
    xml_declaration=True
)

print("Canali associati:", sum(map(len, mapping.values())))
print("Programmi:", count)

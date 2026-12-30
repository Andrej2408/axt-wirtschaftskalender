import urllib.request, re, json
req = urllib.request.Request("https://www.financialjuice.com/feed.ashx?xy=rss", headers={"User-Agent": "AxT-NewsRadar/1.0"})
raw = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
open("fj_debug.txt", "w").write(raw[:6000] + "\n...\nTAGS:" + json.dumps(sorted(set(re.findall(r"<(\w[\w:]*)", raw)))))

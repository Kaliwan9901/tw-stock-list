import sys, urllib.request
sys.path.insert(0, "scripts")
import fetch
import os
urls = os.environ["URLS"].split()
for u in urls:
    print("@@@ ===", u)
    try:
        b = fetch.http_get(u, timeout=25)
        t = b.decode("utf-8", "replace")
        print("@@@", len(b), t[:600].replace("\n", " "))
        import re
        for k in os.environ.get("KEYS", "2330").split(","):
            idx = [m.start() for m in re.finditer(re.escape(k), t)][:3]
            for i in idx:
                print("@@@", k, ":", t[max(0, i-250):i+450].replace("\n", " "))
    except Exception as e:
        print("@@@ ERR", e)

import sys, urllib.request
sys.path.insert(0, "scripts")
import fetch
urls = sys.argv[1:]
for u in urls:
    print("===", u)
    try:
        b = fetch.http_get(u, timeout=25)
        t = b.decode("utf-8", "replace")
        print(len(b)); print(t[:600].replace("\n", " "))
        i = t.find("2330")
        print("...2330:", t[max(0, i-300):i+500].replace("\n", " ") if i >= 0 else "none")
    except Exception as e:
        print("ERR", e)

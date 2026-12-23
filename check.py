"""清田区の競売物件を1日1回確認し、data.json を更新する（標準ライブラリのみ）。"""
import datetime, hashlib, html.parser, json, os, re, time, unicodedata, urllib.error, urllib.request

SOURCE = "https://opendata-web.site/keibai/91/01100/"  # 札幌市の一覧。1日1回、この1ページだけ読む
WARD, TOWN = "札幌市清田区", "平岡"
JST = datetime.timezone(datetime.timedelta(hours=9))
UA = "hiraoka-auction-check/1.0 (personal use; once a day)"


class Page(html.parser.HTMLParser):
    """<article> ごとに、文字とリンクを取り出す。"""
    def __init__(self, src):
        super().__init__(convert_charrefs=True)
        self.items, self.cur, self.skip = [], None, 0
        self.feed(src)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag == "article":
            self.cur = {"text": [], "links": []}
            self.items.append(self.cur)
        href = dict(attrs).get("href")
        if tag == "a" and href and self.cur:
            self.cur["links"].append(href)

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        if tag == "article":
            self.cur = None

    def handle_data(self, s):
        s = " ".join(unicodedata.normalize("NFKC", s).split())
        if s and self.cur and not self.skip:
            self.cur["text"].append(s)


def fetch(url):
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{url} に断られました: {e}")  # 拒否されたら繰り返さない
        except OSError as e:
            if i == 2:
                raise RuntimeError(f"{url} を取得できません: {e}")
            time.sleep(20)


def parse(src):
    """一覧の全物件のうち清田区の戸建てを返す。"""
    items = Page(src).items
    out, readable = [], 0
    for it in items:
        t = " ".join(it["text"])
        key = next((m for h in it["links"] if (m := re.search(r"/(?:map|dl)/(\d+)/(\d+)/", h))), None)
        addr = next((x for x in it["text"] if re.match(r"札幌市\S+区", x) and not x.endswith("の競売物件")), "")
        price = re.search(r"売却基準価額\s*:\s*([\d,]+)\s*円", t)
        if not (key and addr and price):
            continue
        readable += 1
        if WARD not in addr:
            continue
        d = [datetime.date(*map(int, x)).isoformat() for x in re.findall(r"(\d{4})年(\d+)月(\d+)日", t)][:2]
        sold = re.search(r"売却結果\s*:\s*([\d,]+)\s*円", t)
        bids = re.search(r"入札数\s*:\s*(\d+)", t)
        kind = re.search(r"種別\s*:\s*(\S+)", t)
        case = re.search(r"(?:令和|平成)\d+年\s*\(.\)\s*第\d+号", t)
        # 戸建てだけを対象にする。種別が読めないものは見落とさないよう残す
        if kind and "戸建て" not in kind[1]:
            continue
        court, unit = key[1], key[2]
        base = int(price[1].replace(",", ""))
        out.append({
            "id": unit, "address": addr, "type": kind[1] if kind else "", "price": base,
            "minBid": base * 8 // 10,  # 買受可能価額は基準価額の8割（民事執行法60条3項）
            "caseNo": case[0] if case else "", "bidFrom": d[0] if d else "", "bidTo": d[1] if len(d) > 1 else "",
            "url": f"https://opendata-web.site/keibai/91/map/{court}/{unit}/",
            "bit": f"https://www.bit.courts.go.jp/app/detail/pd001/h04?courtId={court}&saleUnitId={unit}",
            "past": bool(sold) or "過去" in " ".join(it["text"][it["text"].index(addr):]).split("売却基準価額")[0],
            "sold": int(sold[1].replace(",", "")) if sold else 0, "bids": int(bids[1]) if bids else 0})
    if readable < 20:
        raise RuntimeError(f"一覧ページの形が想定と違います（読めた物件 {readable} 件）")
    return out


# --- 売り出し中の一戸建て（SUUMO）。物件の内容は保存せず、件数と掲載番号だけを残す ---
SUUMO = "https://suumo.jp/{kind}/hokkaido_/sc_sapporoshikiyota/oz_011100{n}/"
TOWNS = [37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 48]  # 平岡一条〜十条、平岡公園東


def parse_sale(src):
    """町ごとの一覧から {掲載番号: 家を見分ける印}。建築条件付きの土地は除く。"""
    parts = re.split(r'<div[^>]*class="property_unit(?=[ "])[^>]*>', src)[1:]
    if not parts:
        if "条件にあう物件がありません" in src:
            return {}, 0
        raise RuntimeError("SUUMOのページの形が想定と違います")
    out = {}
    for p in parts:
        num = re.search(r"/nc_(\d+)/", p)
        if not num:
            raise RuntimeError("SUUMOの掲載番号を読み取れません")
        t = " ".join(unicodedata.normalize("NFKC", re.sub(r"<[^>]+>", " ", p)).split())
        # 最後の物件のうしろにはおすすめ欄が続くので、面積より前の見出し部分だけで判断する
        if "建築条件付土地" in t.split("土地面積")[0]:
            out[num[1]] = None
            continue
        land = re.search(r"土地面積\s*([\d.,]+)\s*m", t)
        built = re.search(r"築年月\s*(\d{4}年\d+月)", t)
        # 複数の会社が載せている同じ家を1件と数えるため、土地面積と築年月で見分ける
        key = f"{float(land[1].replace(',', ''))}|{built[1]}" if land and built else num[1]
        out[num[1]] = hashlib.sha1(key.encode()).hexdigest()[:10]
    hit = re.search(r"pagination_set-hit[^>]*>\s*([\d,]+)", src)
    return out, int(hit[1].replace(",", "")) if hit else len(out)


def sale(get=None, wait=5):
    get = get or fetch
    res = {}
    for kind in ("chukoikkodate", "ikkodate"):
        found = {}
        for n in TOWNS:
            url = SUUMO.format(kind=kind, n=n)
            got, hit = parse_sale(get(url))
            page = 1
            while len(got) < hit and page < 5:
                page += 1
                time.sleep(wait)
                got.update(parse_sale(get(f"{url}?page={page}"))[0])
            if len(got) < hit:
                raise RuntimeError(f"SUUMOの件数が合いません（{len(got)}/{hit}）")
            found.update(got)
            time.sleep(wait)
        res["used" if kind == "chukoikkodate" else "new"] = {k: v for k, v in found.items() if v}
    if not res["used"]:
        raise RuntimeError("SUUMOの中古が0件です（読み取り失敗とみなします）")
    return res


def diff(cur, base):
    """前の日との差。家の単位で数え、新着には掲載番号を1つ付ける。"""
    if not base:
        return None
    a, b = {}, set()
    for kind in ("used", "new"):
        for num, key in cur[kind].items():
            a.setdefault(key, [kind, num])
        b |= set(base[kind].values())
    return {"added": [v for k, v in a.items() if k not in b], "removed": len(b - set(a))}


def update_sale(data, get=None, now=None, wait=5):
    now = now or datetime.datetime.now(JST)
    today = now.date().isoformat()
    s = data.setdefault("sale", {})
    try:
        cur = sale(get, wait)
    except Exception as e:
        print(f"::warning::{e}")
        s["ok"] = False
        return
    if s.get("cur") and s["cur"]["date"] < today:
        s["base"] = s["cur"]
    s["cur"] = {"date": today, **cur}
    s.update(ok=True, checkedAt=now.isoformat(timespec="seconds"),
             used=len(set(cur["used"].values())), new=len(set(cur["new"].values())),
             listings=len(cur["used"]) + len(cur["new"]),
             baseDate=s.get("base", {}).get("date", ""), diff=diff(cur, s.get("base")))


def town(address):
    m = re.search(r"平岡(?:公園東|[一二三四五六七八九十]+条|\d+条)?", address)
    return m[0] if m else TOWN


def run(data, get=fetch, now=None):
    now = now or datetime.datetime.now(JST)
    today = now.date().isoformat()
    limit = (now.date() - datetime.timedelta(days=4)).isoformat()  # 締切後も開札ごろまでは残す
    rows = parse(get(SOURCE))
    old = {x["id"]: x for x in data["live"]}
    live, seen = [], {}
    for x in rows:
        seen[x["id"]] = x
        if x["past"] or not x["bidTo"] or x["bidTo"] < limit:
            continue
        x = {k: v for k, v in x.items() if k not in ("past", "sold", "bids")}
        o = old.get(x["id"], {})
        # 日程が変わったら（特別売却など）、前の開札日は使わない
        if o.get("bidTo") != x["bidTo"]:
            o = {k: v for k, v in o.items() if k not in ("open", "deposit")}
        live.append({"firstSeen": today, **o, **x})
    ids = {x["id"] for x in live}
    snap = data.get("snap")
    if snap and snap["date"] < today:
        data["base"] = snap
    data["snap"] = {"date": today, "ids": sorted(x["id"] for x in live if TOWN in x["address"])}
    if data.get("base"):
        a, b = set(data["snap"]["ids"]), set(data["base"]["ids"])
        data["auctionDiff"] = {"date": data["base"]["date"], "added": sorted(a - b), "removed": len(b - a)}
    new = [x for x in live if x["id"] not in old]
    gone = [x for x in old.values() if x["id"] not in ids]
    for x in gone:
        if TOWN in x["address"] and not any(h.get("id") == x["id"] for h in data["history"]):
            data["history"].insert(0, {
                "id": x["id"], "date": x.get("viewFrom") or x["firstSeen"], "town": town(x["address"]),
                "type": x["type"], "area": x.get("floor") or x.get("land") or "", "price": x["price"],
                "result": "掲載終了", "url": x["url"]})
    for h in data["history"]:
        r = seen.get(h.get("id"))
        if r and r["sold"] and not h.get("sold"):
            h.update(result="売却", sold=r["sold"], bids=r["bids"])
    note = "、".join([f"新着: {x['address']}" for x in new] + [f"掲載終了: {x['address']}" for x in gone]) or "変化なし"
    entry = {"date": today, "hiraoka": sum(TOWN in x["address"] for x in live), "kiyota": len(live), "note": note}
    keep = [e for e in data["log"] if e["date"] != today or e["note"] not in ("変化なし", "取得失敗", note)]
    data.update(checkedAt=now.isoformat(timespec="seconds"), ok=True, live=live, log=([entry] + keep)[:14])
    return [x for x in new if TOWN in x["address"]]


def main():
    with open("data.json", encoding="utf-8") as f:
        data = json.load(f)
    failed, hits = False, []
    try:
        hits = run(data)
    except Exception as e:
        # 失敗を「0件」と見せない。前回の物件はそのまま残す
        print(f"::error::{e}")
        failed = True
        data["ok"] = False
        today = datetime.datetime.now(JST).date().isoformat()
        n = sum(TOWN in x["address"] for x in data["live"])
        data["log"] = ([{"date": today, "hiraoka": n, "kiyota": len(data["live"]), "note": "取得失敗"}] + data["log"])[:14]
    update_sale(data)
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    if hits:
        with open("new.md", "w", encoding="utf-8") as f:
            for x in hits:
                f.write(f"## {x['address']}\n\n- 種別: {x['type']}\n- 売却基準価額: {x['price']:,}円\n"
                        f"- 入札期間: {x['bidFrom']} 〜 {x['bidTo']}\n- 掲載ページ: {x['url']}\n"
                        f"- 3点セット（裁判所BIT）: {x['bit']}\n\n")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"failed={str(failed).lower()}\nhits={len(hits)}\n")


if __name__ == "__main__":
    main()

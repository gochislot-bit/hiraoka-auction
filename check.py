"""清田区の競売物件を1日1回確認し、data.json を更新する（標準ライブラリのみ）。"""
import datetime, html.parser, json, os, re, sys, time, unicodedata, urllib.parse, urllib.request

BASE = "https://xn--55q36pba3495a.com"
WARD, TOWN = "札幌市清田区", "平岡"
JST = datetime.timezone(datetime.timedelta(hours=9))
UA = "hiraoka-auction-check/1.0 (personal use; once a day)"


class Page(html.parser.HTMLParser):
    """本文の文字を1行ずつ、リンクは印として残す。"""
    def __init__(self, src):
        super().__init__(convert_charrefs=True)
        self.out, self.links, self.title, self.skip, self.in_title = [], [], "", 0, False
        self.feed(src)
        self.text = "\n".join(self.out)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        self.in_title = tag == "title" or (self.in_title and tag != "body")
        href = dict(attrs).get("href")
        if tag == "a" and href:
            self.links.append(href)
            self.out.append(f"<<{href}>>")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        if tag == "title":
            self.in_title = False

    def handle_data(self, s):
        s = " ".join(unicodedata.normalize("NFKC", s).split())
        if self.skip or not s:
            return
        if self.in_title:
            self.title += s
        else:
            self.out.append(s)


def fetch(url):
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except OSError as e:
            if i == 2:
                raise RuntimeError(f"{url} を取得できません: {e}")
            time.sleep(20)


def find_ids(src):
    """一覧ページから清田区の物件番号を返す。0件は明示されているときだけ認める。"""
    p = Page(src)
    ids = []
    parts = re.split(r"<<[^>\n]*/auction/(\d+)\.html[^>\n]*>>", p.text)
    for n, body in zip(parts[1::2], parts[2::2]):
        if WARD in body and n not in ids:
            ids.append(n)
    if not ids and "該当物件がありません" not in p.text:
        raise RuntimeError("一覧ページの形が想定と違います")
    pages = {int(m) for h in p.links for m in re.findall(r"[?&]page=(\d+)", h)}
    return ids, max(pages, default=1)


def dates(text, label, n):
    m = re.search(rf"{label}\s*((?:\d{{4}})年\d+月\d+日[\s\S]{{0,60}})", text)
    if not m:
        return [""] * n
    out, prev = [], None
    for y, mo, d in re.findall(r"(?:(\d{4})年)?(\d+)月(\d+)日", m[1])[:n]:
        y, mo, d = int(y or prev.year), int(mo), int(d)
        if prev and (y, mo) < (prev.year, prev.month):
            y += 1
        prev = datetime.date(y, mo, d)
        out.append(prev.isoformat())
    return out + [""] * (n - len(out))


def parse_detail(num, src):
    p = Page(src)
    t = re.sub(r"<<[^\n]*>>\n?", "", p.text)

    def get(pat):
        m = re.search(pat, t)
        return " ".join(m[1].split()) if m else ""

    def yen(label):
        v = get(rf"{label}\s*([\d,]+)\s*円")
        return int(v.replace(",", "")) if v else ""

    head = re.search(r"([\d,]+(?:億[\d,]*)?)万円\s*(\S+)\s+[\d,.]+\s*m", t)
    address = get(r"所在地\s*\(地番\)\s*([\s\S]+?)\s*\n(?:住居表示|評価上の交通|参考交通|延床面積|専有面積|土地面積)")
    address = address.removeprefix("北海道").strip()
    if WARD not in address:
        raise RuntimeError(f"物件 {num} の所在地を読み取れません")
    name = re.search(r"「(.+?)」", p.title)
    if name:
        address += f"（{name[1]}）"
    bid = dates(t, "入札期間", 2)
    bit = next((h for h in p.links if h.startswith("https://www.bit.courts.go.jp/app/detail/")), "")
    price = yen("売却基準価額") or (int(head[1].replace(",", "")) * 10000 if head and "億" not in head[1] else "")
    if not price:
        raise RuntimeError(f"物件 {num} の価格を読み取れません")
    return {
        "id": num, "address": address, "type": head[2] if head else "",
        "price": price, "minBid": yen("買受可能価額"), "deposit": yen("買受申出保証額"),
        "floor": get(r"(?:延床面積|専有面積)[^\d\n]*\s*([\d,.]+)\s*m"),
        "land": get(r"土地面積[^\d\n]*\s*([\d,.]+)\s*m"),
        "layout": get(r"間取り\s*(\d+[SLDKR+]+)"),
        "built": get(r"築年月\s*([^\n]+)"), "occupancy": get(r"占有者\s*([^\n]+)"),
        "caseNo": get(r"事件番号\s*([^\n]+)"),
        "viewFrom": dates(t, "閲覧開始日", 1)[0], "bidFrom": bid[0], "bidTo": bid[1],
        "open": dates(t, "開札日", 1)[0], "url": f"{BASE}/auction/{num}.html", "bit": bit,
    }


def town(address):
    m = re.search(r"平岡(?:公園東|[一二三四五六七八九十]+条|\d+条)?", address)
    return m[0] if m else TOWN


def run(data, get=fetch, now=None, wait=3):
    now = now or datetime.datetime.now(JST)
    today = now.date().isoformat()
    q = f"{BASE}/auction/find?" + urllib.parse.urlencode({"pid": 1, "q": WARD})
    ids, last = find_ids(get(q))
    for n in range(2, min(last, 10) + 1):
        time.sleep(wait)
        ids += [i for i in find_ids(get(f"{q}&page={n}"))[0] if i not in ids]
    old = {x["id"]: x for x in data["live"]}
    live = []
    for i in ids:
        time.sleep(wait)
        x = parse_detail(i, get(f"{BASE}/auction/{i}.html"))
        x["firstSeen"] = old.get(i, {}).get("firstSeen", today)
        live.append(x)
    new = [x for x in live if x["id"] not in old]
    gone = [x for x in old.values() if x["id"] not in ids]
    for x in gone:
        if TOWN in x["address"] and not any(h["url"] == x["url"] for h in data["history"]):
            data["history"].insert(0, {
                "date": x["viewFrom"] or x["firstSeen"], "town": town(x["address"]), "type": x["type"],
                "area": x["floor"] or x["land"], "price": x["price"], "result": "掲載終了", "url": x["url"]})
    note = "、".join([f"新着: {x['address']}" for x in new] + [f"掲載終了: {x['address']}" for x in gone]) or "変化なし"
    entry = {"date": today, "hiraoka": sum(TOWN in x["address"] for x in live), "kiyota": len(live), "note": note}
    data.update(checkedAt=now.isoformat(timespec="seconds"), ok=True, live=live,
                log=([entry] + [e for e in data["log"] if e["date"] != today or e["note"] not in ("変化なし", "取得失敗", note)])[:14])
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
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    if hits:
        with open("new.md", "w", encoding="utf-8") as f:
            for x in hits:
                f.write(f"## {x['address']}\n\n- 種別: {x['type']}\n- 売却基準価額: {x['price']:,}円\n"
                        f"- 入札期間: {x['bidFrom']} 〜 {x['bidTo']}\n- 開札日: {x['open']}\n- 掲載ページ: {x['url']}\n"
                        f"- 3点セット（裁判所BIT）: {x['bit'] or 'https://www.bit.courts.go.jp/'}\n\n")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"failed={str(failed).lower()}\nhits={len(hits)}\n")


if __name__ == "__main__":
    main()

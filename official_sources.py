"""Read-only exchange announcement adapters. Timestamps are publication times."""
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
import json
import re
import time
from urllib.parse import urlencode, urljoin


class PartialCoverage(RuntimeError):
    def __init__(self, message, rows):
        super().__init__(message)
        self.rows = rows


@dataclass(frozen=True)
class Page:
    rows: list
    more: bool
    sorted: bool = True


def stamp(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    if isinstance(value, str) and not value.isdecimal():
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    number = int(value)
    return datetime.fromtimestamp(number / 1000 if number > 10**11 else number, timezone.utc)


def row(name, id_, title, link, published, category="", **extra):
    return dict(no=f"{name}:{id_}", source=f"{name} 官方公告", exchange=name,
                time=stamp(published).isoformat(), source_url=link,
                zh=unescape(title) if re.search(r"[\u3400-\u9fff]", title) else "",
                en=unescape(title) if not re.search(r"[\u3400-\u9fff]", title) else "",
                category=category, official=True,
                collected_at=datetime.now(timezone.utc).isoformat(), **extra)


class CatalogTitles(HTMLParser):
    def __init__(self):
        super().__init__()
        self.id = None
        self.title = {}
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.id = None
            match = re.fullmatch(r"/zh-CN/support/announcement/detail/([a-f0-9]{32})",
                                 dict(attrs).get("href", ""))
            if match:
                self.id = match[1]
                self.parts = []

    def handle_data(self, data):
        if self.id:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.id:
            self.title[self.id] = "".join(self.parts).strip()
            self.id = None


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(value):
    parser = PlainText()
    parser.feed(value or "")
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


def script_object(html, marker):
    match = re.search(marker, html)
    if not match:
        raise ValueError("公告页面缺少预期结构")
    return json.JSONDecoder().raw_decode(html[match.end():].lstrip())[0]


def fetch_binance(get, start, end):
    host = "https://www.binance.com"
    titles = CatalogTitles()
    try:
        titles.feed(get(host + "/zh-CN/support/announcement/list/93").decode())
    except (ValueError, RuntimeError):
        print("Binance 中文目录暂不可用")
    path = host + "/bapi/apex/v1/public/apex/cms/article/list/query"

    def page(n):
        data = get(path + "?" + urlencode(dict(type=1, pageNo=n, pageSize=50)), as_json=True)
        catalogs = data["data"]["catalogs"]
        rows = []
        for catalog in catalogs:
            for entry in catalog["articles"]:
                code = entry["code"]
                item = row("Binance", code, entry["title"],
                           f"{host}/en/support/announcement/detail/{code}",
                           entry["releaseDate"], catalog["catalogName"])
                item["zh"] = titles.title.get(code, item["zh"])
                rows.append(item)
        return Page(rows, any(len(c["articles"]) == 50 for c in catalogs), False)

    return paginate(page, start, end)


def fetch_gate(get, start, end):
    def page(n):
        data = get("https://api.gateio.ws/api/v4/ann/list_article",
                   payload=dict(page=str(n), size="50", lang="cn", pinned=0), as_json=True)["data"]
        rows = [row("Gate", x["id"], x["title"], urljoin("https://www.gate.com/zh", x["url"]),
                    x["release_timestamp"], str(x["cate_id"]), desc=x.get("brief"),
                    pinned=bool(x.get("is_top"))) for x in data["list"]]
        return Page(rows, bool(rows) and n * 50 < int(data["total"]))

    return paginate(page, start, end)


def fetch_bybit(get, start, end):
    host = "https://announcements.bybit.com"
    url = "https://api.bybit.com/v5/announcements/index?"
    try:
        def public(n):
            query = urlencode(dict(locale="zh-TW", type="latest_activities", limit=50, page=n))
            data = get(url + query, as_json=True)
            if data["retCode"] != 0:
                raise ValueError("Bybit 公告 API 返回错误")
            records = data["result"]["list"]
            rows = [row("Bybit", x["url"].rstrip("/").split("-")[-1], x["title"],
                        x["url"], x["publishTime"], "latest_activities",
                        desc=x.get("description"), activity_start=x.get("startDateTimestamp"),
                        activity_end=x.get("endDateTimestamp")) for x in records]
            return Page(rows, n * 50 < int(data["result"]["total"]))
        campaigns = paginate(public, start, end)
    except (RuntimeError, ValueError, KeyError, TypeError) as error:
        print(f"Bybit 公告 API 不可用（{type(error).__name__}），使用官网公告索引")
        campaigns = []

    def website(n):
        data = get("https://api2.bybit.com/announcements/api/search/v1/index/announcement-posts_zh-TW",
                   payload={"data": {"query": "", "page": n - 1, "hitsPerPage": 50}},
                   as_json=True)["result"]
        rows = [row("Bybit", x["url"].rstrip("/").split("-")[-1], x["title"], urljoin(host, x["url"]),
                    x["publish_time"], x["category"]["key"], desc=x.get("description"),
                    activity_start=x.get("start_date_timestamp"), activity_end=x.get("end_date_timestamp"),
                    pinned=bool(x.get("is_top"))) for x in data["hits"] if x.get("publish_time")]
        return Page(rows, n * 50 < int(data["nbHits"]), False)

    try:
        return campaigns + paginate(website, start, end)
    except (RuntimeError, ValueError, KeyError, TypeError):
        if campaigns:
            print("Bybit 官网公告索引部分不可用")
            return campaigns
        raise


def mexc_activity_pages(get, start, end):
    host = "https://www.mexc.com"
    rows = []
    for status in ("upcoming", "ongoing"):
        try:
            html = get(f"{host}/announcements/latest-events/{status}").decode()
            fragments = []
            for marker in re.finditer(r"self\.__next_f\.push\(\[1,", html):
                chunk = json.JSONDecoder().raw_decode(html[marker.end():])[0]
                fragments.append(chunk)
            articles = script_object("".join(fragments), r'"_sectionArticles":\s*')
            for x in articles:
                published = x.get("publishTime") or x["displayTime"]
                if start <= stamp(published) < end:
                    dates = x.get("activityData") or {}
                    rows.append(row("MEXC", x["id"], x["title"], f"{host}/announcements/{x['id']}",
                                    published, "Latest Events", activity_start=dates.get("startTime"),
                                    activity_end=dates.get("endTime"), desc=x.get("description")))
        except (RuntimeError, ValueError, KeyError, TypeError) as error:
            print(f"MEXC 官方活动页 {status} 不可用（{type(error).__name__}）")
    return rows


def fetch_mexc(get, start, end):
    host = "https://www.mexc.com"
    base = host + "/help/announce/api/en-US/section/"
    campaigns = []
    failures = []
    # The official section identifiers also allow direct access if the index is unavailable.
    ids = {"Latest Events": 15425930840825, "MX Exclusives": 15425930840819,
           "0 Fees": 15425930840843, "New Listings": 15425930840821}
    try:
        sections = get(base + "360000254192/sections", as_json=True)["data"]
        ids.update({x["name"]: x["id"] for x in sections})
    except (RuntimeError, ValueError, TypeError, KeyError):
        print("MEXC 分类目录不可用，直接读取官方栏目")
    for name in ("Latest Events", "MX Exclusives", "0 Fees", "New Listings"):
        def page(n):
            endpoint = f"{base}{ids[name]}/articles?page={n}&perPage=20"
            data = get(endpoint, as_json=True)["data"]
            rows = [row("MEXC", x["id"], x["title"], urljoin(host, x["routerUrl"]),
                        x["createdAt"], name, pinned=bool(x.get("top"))) for x in data["results"]]
            return Page(rows, n < int(data["pageCount"]))
        try:
            campaigns.extend(paginate(page, start, end))
        except (RuntimeError, ValueError, TypeError, KeyError):
            failures.append(name)
    if failures:
        campaigns.extend(mexc_activity_pages(get, start, end))
        try:
            def announcements(n):
                data = get("https://api.mexc.com/api/v3/announcements?" +
                           urlencode(dict(language="en-US", page=n, limit=100)), as_json=True)
                if data.get("code") != 0:
                    raise ValueError("MEXC 公告 API 返回错误")
                section = data["data"][0]
                items = section["details"]
                rows = [row("MEXC", x["url"].rstrip("/").split("-")[-1], x["title"],
                            x["url"], x["postTime"], "All Announcements") for x in items]
                return Page(rows, n < int(section["totalPage"]))
            campaigns.extend(paginate(announcements, start, end))
            print("MEXC 已用官方公告 API 补查")
        except (RuntimeError, ValueError, KeyError, TypeError, IndexError) as error:
            print(f"MEXC 官方公告 API 补查失败（{type(error).__name__}）")
        raise PartialCoverage(f"MEXC 部分栏目采集失败：{', '.join(failures)}；已保留补查结果，活动页覆盖仍待核实", campaigns)
    return campaigns


def fetch_okx(get, start, end):
    host = "https://www.okx.com"
    def page(n):
        url = host + "/zh-hans/help/section/latest-events" + (f"/page/{n}" if n > 1 else "")
        html = get(url).decode()
        match = re.search(r'<script[^>]*data-id="__app_data_for_ssr__"[^>]*>\s*', html)
        if match:
            doc = json.JSONDecoder().raw_decode(html[match.end():])[0]
            data = doc["appContext"]["initialProps"]["sectionData"]["articleList"]
        else:
            wrapper = re.search(r'parseData\(\s*(?="\{\\"appContext)', html)
            if not wrapper:
                raise ValueError("OKX 活动页缺少发布数据")
            encoded = json.JSONDecoder().raw_decode(html[wrapper.end():])[0]
            doc = json.loads(encoded)
            data = doc["appContext"]["initialProps"]["sectionData"]["articleList"]
        rows = [row("OKX", x["slug"], x["title"], host + "/zh-hans/help/" + x["slug"],
                    x["publishTime"], "latest-events") for x in data["list"]]
        return Page(rows, n * int(data["pageSize"]) < int(data["total"]))
    try:
        return paginate(page, start, end)
    except (RuntimeError, ValueError, KeyError, TypeError):
        print("OKX 活动页面不可用，检查官方公告 API")
        data = get(host + "/api/v5/support/announcements", as_json=True)
        rows = [row("OKX", x["url"], x["title"], x["url"], x["pTime"], x["annType"])
                for group in data["data"] for x in group["details"]]
        raise PartialCoverage("OKX 活动栏目不可用，公共公告 API 仅提供部分覆盖",
                              [x for x in rows if start <= stamp(x["time"]) < end])


def fetch_bitget(get, start, end):
    host = "https://www.bitget.com"
    def page(n):
        url = host + "/zh-CN/support/sections/4413154768537" + (f"/{n}" if n > 1 else "")
        html = get(url).decode()
        state = script_object(html, r"window\.__ZEUS_REACT_QUERY_STATE__\s*=\s*")
        data = next(q["state"]["data"]["sectionArticle"] for q in state["queries"]
                    if q["queryKey"][0] == "sections")
        rows = [row("Bitget", x["contentId"], x["title"],
                    host + "/zh-CN/support/articles/" + str(x["contentId"]),
                    x["showTime"], "competitions and promotions",
                    pinned=bool(x.get("topContent"))) for x in data["items"]]
        return Page(rows, bool(re.search(r'rel="next"', html)))
    try:
        return paginate(page, start, end)
    except (RuntimeError, ValueError, KeyError, TypeError, StopIteration):
        print("Bitget 活动页面不可用，改查官方公告 API")
        query = urlencode(dict(language="zh_CN", startTime=int(start.timestamp()*1000),
                               endTime=int(end.timestamp()*1000)))
        url = "https://api.bitget.com/api/v3/public/annoucements?" + query
        data = get(url, as_json=True)
        if data["code"] != "00000":
            raise ValueError("Bitget 公告 API 返回错误")
        rows = [row("Bitget", x["annId"], x["annTitle"], x["annUrl"], x["cTime"], x["annType"])
                for x in data["data"]]
        raise PartialCoverage("Bitget 活动栏目不可用，官方公告 API 仅提供部分覆盖",
                              [x for x in rows if start <= stamp(x["time"]) < end])


def fetch_kucoin(get, start, end):
    host = "https://www.kucoin.com"
    def page(n):
        query = urlencode(dict(category="activities", lang="zh_HK", page=n, pageSize=20))
        data = get(f"{host}/_api/cms/articles?{query}", as_json=True)
        if not data.get("success"):
            raise ValueError("KuCoin 活动栏目返回错误")
        rows = [row("KuCoin", x["id"], x["title"], host + "/announcement" + x["path"],
                    x["publish_ts"], "activities", desc=x.get("summary"),
                    pinned=bool(x.get("stick"))) for x in data["items"]]
        return Page(rows, n < int(data["totalPage"]))
    try:
        return paginate(page, start, end)
    except (RuntimeError, ValueError, KeyError, TypeError):
        print("KuCoin 中文活动目录不可用，改查公开公告 API")

    def public(n):
        query = urlencode(dict(annType="activities", lang="en_US", page=n, pageSize=20,
                               startTime=int(start.timestamp() * 1000),
                               endTime=int(end.timestamp() * 1000)))
        result = get("https://api.kucoin.com/api/v3/announcements?" + query, as_json=True)
        if result["code"] != "200000":
            raise ValueError("KuCoin 公告 API 返回错误")
        data = result["data"]
        rows = [row("KuCoin", x["annId"], x["annTitle"], x["annUrl"],
                    x["cTime"], "activities", desc=x.get("annDesc")) for x in data["items"]]
        return Page(rows, n * 20 < int(data["totalNum"]))
    return paginate(public, start, end)


def bingx_notice_page(html):
    data = script_object(html, r'<script[^>]+id="__NUXT_DATA__"[^>]*>\s*')
    payload = next(item for item in data if isinstance(item, dict)
                   and {"sections", "articles", "total"} <= item.keys())
    articles = data[payload["articles"]]
    if articles and articles[0] in ("Reactive", "ShallowReactive"):
        articles = data[articles[1]]
    if not isinstance(articles, list):
        raise ValueError("BingX 公告列表结构异常")
    records = []
    for index in articles:
        item = data[index]
        if not isinstance(item, list) or item[0] != "null" or (len(item) - 1) % 2:
            raise ValueError("BingX 公告字段结构异常")
        records.append({key: data[value] for key, value in zip(item[1::2], item[2::2])})
    return records, int(data[payload["total"]])


def fetch_bingx(get, start, end):
    host = "https://bingx.com"
    base = host + "/zh-tc/support/notice-center"
    results = []
    incomplete = False
    for section, category in (("/11257060320143", "latest-events"), ("", "announcement")):
        try:
            items, total = bingx_notice_page(get(base + section).decode())
            results.extend(
                row("BingX", x["articleId"], x["title"],
                    f"{host}/zh-tc/support/articles/{x['articleId']}", x["createTime"], category)
                for x in items if start <= stamp(x["createTime"]) < end
            )
            ordinary_times = [stamp(x["createTime"]) for x in items if not x.get("promoted")]
            if total > len(items) and (not ordinary_times or min(ordinary_times) >= start):
                incomplete = True
        except (RuntimeError, ValueError, KeyError, TypeError, IndexError, StopIteration):
            incomplete = True
    if incomplete:
        raise PartialCoverage("BingX 部分官方公告栏目不可用或未覆盖窗口；保留已取得数据", results)
    return results


def fetch_zendesk_articles(get, host, locale, section, start, end, exchange, scope="sections"):
    path = f"https://{host}/api/v2/help_center/{locale}/{scope}/{section}/articles.json"
    records = []
    for page in range(1, 21):
        data = get(path + "?" + urlencode({"page": page, "per_page": 100,
                                          "sort_by": "created_at", "sort_order": "desc"}), as_json=True)
        for article in data["articles"]:
            if article.get("draft"):
                continue
            published = stamp(article["created_at"])
            if start <= published < end:
                item = row(exchange, article["id"], article["title"], article["html_url"],
                           article["created_at"],
                           "official-activities" if str(article.get("section_id")) in
                           ("13762039477017", "57068501750297") else "announcement",
                           desc=plain_text(article.get("body")),
                           updated_at=article.get("updated_at"),
                           section_id=article.get("section_id"))
                records.append(item)
        if data["articles"] and all(stamp(x["created_at"]) < start for x in data["articles"]):
            return records
        if page >= data["page_count"]:
            return records
        time.sleep(0.4)
    raise ValueError("Zendesk 公告分页超过上限")


def bitunix_center(get, end):
    """Read the public SSR campaign cards. They do not expose a publication time."""
    host = "https://www.bitunix.com"
    html = get(host + "/activity/welfare-center?centerTab=campaign").decode()
    payload = script_object(html, r"Object\.assign\(window\.__custom__nuxt__payload,\s*")
    cards = []
    for key, data in payload.items():
        if not key.startswith("__welfare-campaign__activity-center-") or not isinstance(data, dict):
            continue
        if int(data.get("pages", 1)) > 1:
            raise PartialCoverage("Bitunix 活动中心存在未读取的分页", cards)
        for card in data.get("records", []):
            if card.get("activityStatus") == "EXPIRED":
                continue
            code = card.get("activityCode") or card.get("id")
            link = urljoin(host, card.get("url") or "")
            if not code or not link.startswith(host + "/activity"):
                continue
            item = row("Bitunix", code, card.get("activityName") or card.get("title") or "",
                       link, end, "activity-center", activity_start=card.get("activityStartTime"),
                       activity_end=card.get("activityEndTime"), publication_basis="first_seen")
            item["source"] = "Bitunix 官方活动中心"
            cards.append(item)
    return cards


def bitunix_known_topic(get, end):
    """Track a verified official campaign URL absent from the public center cards."""
    url = "https://www.bitunix.com/activity/basic/DecemberSpecial"
    html = get(url).decode()
    match = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not match:
        raise ValueError("Bitunix 独立专题缺少活动数据")
    values = json.loads(match[1])
    campaign = next((x for x in values if isinstance(x, dict) and
                     {"id", "title", "startTime", "endTime", "ruleDescription"} <= x.keys() and
                     values[x["title"]] == "December Special"), None)
    if not campaign:
        raise ValueError("Bitunix December Special 专题缺少活动详情")
    ends = values[campaign["endTime"]]
    if stamp(ends) < end:
        return []
    item = row("Bitunix", values[campaign["id"]], values[campaign["title"]], url,
               end, "activity-center", desc=plain_text(values[campaign["ruleDescription"]]),
               activity_start=values[campaign["startTime"]], activity_end=ends,
               publication_basis="first_seen")
    item["source"] = "Bitunix 官方独立活动专题"
    return [item]


def fetch_bitunix(get, start, end):
    rows = []
    failed = []
    for scope, section in (("sections", "13762039477017"),
                           ("sections", "57068501750297"),
                           ("categories", "13760946490649")):
        try:
            rows.extend(fetch_zendesk_articles(get, "support.bitunix.com", "en-us",
                                               section, start, end, "Bitunix", scope))
        except (RuntimeError, ValueError, KeyError, TypeError):
            failed.append(section)
    try:
        rows.extend(bitunix_center(get, end))
    except (RuntimeError, ValueError, KeyError, TypeError) as error:
        failed.append("activity-center")
    try:
        rows.extend(bitunix_known_topic(get, end))
    except (RuntimeError, ValueError, KeyError, TypeError, IndexError):
        failed.append("DecemberSpecial")
    rows = list({item["no"]: item for item in rows}.values())
    if failed:
        raise PartialCoverage("Bitunix 部分官方栏目不可用：" + ", ".join(failed), rows)
    raise PartialCoverage("Bitunix 公告及公开活动卡片已读取；Token Splash 和用户专属奖励覆盖待核实", rows)


def fetch_deepcoin(get, start, end):
    raise PartialCoverage("Deepcoin 新官网返回 403；服务条款 2.3 要求自动采集取得书面许可", [])


def paginate(fetch_page, start, end):
    records = []
    seen = set()
    for n in range(1, 13):
        result = fetch_page(n)
        signature = tuple(x["no"] for x in result.rows)
        if signature in seen:
            raise ValueError("活动分页返回重复页面")
        seen.add(signature)
        records.extend(x for x in result.rows if start <= stamp(x["time"]) < end)
        times = [stamp(x["time"]) for x in result.rows if not x.get("pinned")]
        if not result.more or not result.rows or (times and result.sorted and max(times) < start):
            return records
        # The index is not strictly chronological. Read several pages past the boundary.
        if not result.sorted and n >= 3 and times and max(times) < start:
            return records
        time.sleep(0.4)
    raise ValueError("活动分页达到上限，无法确认覆盖完整")


FETCHERS = {
    "Binance": fetch_binance, "OKX": fetch_okx, "Bybit": fetch_bybit,
    "Gate": fetch_gate, "MEXC": fetch_mexc, "Bitget": fetch_bitget,
    "BingX": fetch_bingx, "KuCoin": fetch_kucoin,
    "Bitunix": fetch_bitunix, "Deepcoin": fetch_deepcoin,
}

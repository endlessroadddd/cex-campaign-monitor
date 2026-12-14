"""Build one daily exchange digest and send it to each configured Lark group."""
import argparse
import base64
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from html import escape
from html.parser import HTMLParser
import hashlib
import hmac
import json
import os
import re
import subprocess
import time
import unicodedata
from urllib.parse import urlencode, urlsplit, urlunsplit

from delivery_state import DeliveryState, github
from official_sources import FETCHERS, PartialCoverage

BEIJING = timezone(timedelta(hours=8))
EQN = "https://api.eqn.news"
BINANCE = "https://www.binance.com"
TITLE = "交易所竞品活动日报"
EXCHANGES = {
    "Binance": (("binance ", "binance."), ("binance.com",), ("binance", "binancewallet", "binancealpha")),
    "OKX": (("okx ",), ("okx.com",), ("okx", "okxweb3")),
    "Bybit": (("bybit ",), ("bybit.com",), ("bybit_official",)),
    "Gate": (("gate ", "gate.io "), ("gate.com", "gate.io"), ("gate", "gate_io")),
    "MEXC": (("mexc ",), ("mexc.com",), ("mexcofficial",)),
    "Bitget": (("bitget ",), ("bitget.com",), ("bitgetglobal",)),
    "BingX": (("bingx ",), ("bingx.com",), ("bingx",)),
    "KuCoin": (("kucoin ",), ("kucoin.com",), ("kucoin",)),
    "Bitunix": (("bitunix ",), ("bitunix.com",), ("bitunixofficial",)),
    "Deepcoin": (("deepcoin ",), ("deepcoin.com", "deepcoin.zendesk.com"), ("deepcoin_news",)),
}
PROMOTION = re.compile(
    r"空投|交易赛|竞赛|大赛|锦标赛|交易挑战|交易競賽|競賽|大賽|挑戰賽|瓜分|奖池|獎池|奖励|獎勵|返现|返現|返佣|返傭|激励计划|限时加息|限時加息|抽奖|抽獎|"
    r"手续费(?:优惠|折扣|减免)|免(?:交易)?手续费|零(?:交易)?手续费|限时优惠|"
    r"签到|邀请计划|福利|认购|双币投资限时|專屬獎|新客獎|新人獎|限時優惠|手續費折扣|零手續費|免手續費|紅包|佣金返還|"
    r"airdrop|competition|tournament|giveaway|prize pool|\brewards?\b|cashback|\bwin up to\b|trading challenge|fee rebate|"
    r"zero[- ](?:trading[- ])?fee|fee[- ]free|fee discount|\blaunch(?:pool|pad)\b|"
    r"\bjumpstart\b|\bpoolx\b|\bpre[- ]tge\b|\bearn\b.*\bbonus\b", re.I
)
CAMPAIGN = re.compile(r"活动|campaign|promotion|event", re.I)
EXCLUDED = re.compile(
    r"活动结果|竞赛结果|获奖名单|得奖名单|得獎名單|奖励发放公告|獎勵發放公告|奖励(?:已|已完成|发放完毕)|"
    r"winners? announcement|rewards? (?:have been |successfully )?distributed|"
    r"campaign results|competition results|系统维护|充提暂停|提现暂停|下架|下线|下線|研究院|月报|周报|NFT.{0,24}迁移|代币迁移|nft migration|token migration|P2P.{0,20}支持哪些|利率调整|费率时间周期调整|合约参数|暂停公告|"
    r"scheduled maintenance|delisting|暂停(?:充提|提现)", re.I
)
ARTICLE = re.compile(r"/en/support/announcement/detail/[0-9a-f]{32}$")
ARCHIVE = re.compile(r"/public/archive/bn-[\w-]+$")


class TransportError(RuntimeError):
    def __init__(self, service, code):
        super().__init__(f"{service} 请求失败（curl {code}）")
        self.code = code


def http(url, body=None, read_only=False):
    args = ["curl", "--silent", "--show-error", "--compressed",
            "--connect-timeout", "10", "--max-time", "25"]
    if body is None or read_only:
        args += ["--fail", "--retry", "2", "--retry-max-time", "45"]
    if body is None:
        args += ["--", url]
    else:
        # Keep the webhook out of process arguments. A POST timeout is ambiguous.
        args += ["--config", "-", "-H", "Content-Type: application/json"]
        if not read_only:
            args += ["--write-out", "\n%{http_code}"]
    config = None
    if body is not None:
        config = (f'url = "{url}"\n'
                  f'data-binary = {json.dumps(body.decode(), ensure_ascii=False)}\n').encode()
    result = subprocess.run(
        args, input=config,
        capture_output=True, check=False,
    )
    if result.returncode:
        service = urlsplit(url).hostname
        raise TransportError(service, result.returncode)
    return result.stdout


def window(at):
    local = at.astimezone(BEIJING)
    report_day = local.date()
    if local.hour < 9:
        report_day -= timedelta(days=1)
    end = datetime.combine(report_day, datetime.min.time(), BEIJING)
    lookback_days = 3 if report_day.weekday() >= 5 else 1
    return end - timedelta(days=lookback_days), end


def delivered_keys_for_window(state, start, end):
    # A weekend recap intentionally repeats activities from the previous days.
    return () if end - start > timedelta(days=1) else state.reserved_keys()


def fetch_news(start, end):
    seen = set()
    params = {"limit": 50}
    for page in range(150):
        if page:
            time.sleep(0.4)
        data = json.loads(http(f"{EQN}/public/v1/news?{urlencode(params)}"))
        rows = data["items"]
        times = [datetime.fromisoformat(row["time"]) for row in rows]
        for row, stamp in zip(rows, times):
            if start <= stamp < end:
                yield row
        cursor = data["next_cursor"]
        if not cursor or (times and min(times) < start):
            return
        if cursor in seen or not rows:
            break
        seen.add(cursor)
        params["before"] = cursor
    raise RuntimeError("方程式新闻分页异常，无法确认完整的统计窗口")


def normalize(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", value)


class BinanceCatalog(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = defaultdict(set)
        self.href = ""
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href", "")
            self.parts = []

    def handle_data(self, data):
        if self.href:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            if ARTICLE.fullmatch(self.href):
                title = normalize("".join(self.parts))
                self.links[title].add(BINANCE + self.href)
            self.href = ""

    def resolve(self, title):
        matches = self.links.get(normalize(title), set())
        return next(iter(matches)) if len(matches) == 1 else None


def load_binance_catalog():
    catalog = BinanceCatalog()
    query = urlencode({"type": 1, "catalogId": 93, "pageNo": 1, "pageSize": 50})
    endpoint = f"{BINANCE}/bapi/composite/v1/public/cms/article/list/query?{query}"
    try:
        response = json.loads(http(endpoint))
        for section in response["data"]["catalogs"]:
            for article in section["articles"]:
                code = article["code"]
                if re.fullmatch(r"[0-9a-f]{32}", code):
                    href = f"{BINANCE}/en/support/announcement/detail/{code}"
                    catalog.links[normalize(article["title"])].add(href)
    except (RuntimeError, ValueError, KeyError, TypeError):
        print("币安官方公告 JSON 目录读取失败，尝试公告网页")
    try:
        catalog.feed(http(f"{BINANCE}/en/support/announcement/list/93").decode())
    except (RuntimeError, UnicodeError):
        print("币安官方公告网页读取失败")
    return catalog


def owned_link(url, domains, accounts):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.port not in (None, 443)):
        return None
    host = parsed.hostname
    if host in ("x.com", "twitter.com", "www.x.com", "www.twitter.com"):
        match = re.fullmatch(r"/([^/]+)/status/(\d+)/?", parsed.path)
        if match and match[1].casefold() in accounts:
            return f"https://x.com/{match[1]}/status/{match[2]}"
        return None
    if not any(host == domain or host.endswith("." + domain) for domain in domains):
        return None
    if parsed.path in ("", "/"):
        return None
    query = "&".join(
        field for field in parsed.query.split("&")
        if field and not field.casefold().startswith(("utm_", "ref=", "referral="))
    )
    return urlunsplit(("https", host, parsed.path.rstrip("/"), query, ""))


def official_request(url, as_json=False, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    result = http(url, body, read_only=True)
    return json.loads(result) if as_json else result


def fetch_sources(start, end, watermarks):
    jobs = {"Equation News": lambda begin: list(fetch_news(begin, end))}
    for name, fetcher in FETCHERS.items():
        jobs[name] = lambda begin, fetcher=fetcher: fetcher(official_request, begin, end)
    rows = []
    successful = {}
    with ThreadPoolExecutor(max_workers=7) as pool:
        futures = {}
        for name, job in jobs.items():
            last = watermarks.get(name)
            begin = start
            if last is not None:
                overlap = datetime.fromisoformat(last) - timedelta(hours=2)
                begin = max(end - timedelta(days=4), min(start, overlap))
            futures[name] = pool.submit(job, begin)
        for name, future in futures.items():
            try:
                records = future.result()
            except PartialCoverage as error:
                print(str(error))
                rows.extend(error.rows)
                continue
            except (RuntimeError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
                print(f"{name} 采集失败（{type(error).__name__}）")
                continue
            print(f"{name} 采集成功，窗口内 {len(records)} 条公告")
            rows.extend(records)
            successful[name] = end.isoformat()
    if not successful and not rows:
        raise RuntimeError("所有来源均未能完成采集")
    return rows, successful


def chinese_title(row):
    title = (row.get("zh") or "").strip()
    if PROMOTION.search(title):
        return title
    points = (((row.get("ai") or {}).get("summary") or {}).get("points") or [])
    snippets = [point.get("zh") or "" for point in points]
    snippets.append(row.get("desc") or "")
    for snippet in snippets:
        for sentence in re.split(r"[。！？\n]", snippet):
            if ("..." not in sentence and re.search(r"[\u3400-\u9fff]", sentence)
                    and PROMOTION.search(sentence) and not EXCLUDED.search(sentence)):
                return sentence.strip()
    if title:
        return title
    english = row.get("en") or ""
    feedback = re.search(r"share your ideas.*?win up to ([\d,.]+\s*[A-Z]{2,8})", english, re.I)
    if feedback:
        return f"{row['exchange']} 征集产品建议，参与者最高可获 {feedback.group(1)} 奖励"
    # Only translate mechanisms that are explicit in the official title.
    # Unknown English copy remains unresolved for later review.
    amount = re.search(r"(?:up to |win |share |get |earn )(?:over )?([\d,.]+\s*(?:USDT|USD|EUR|%|U))", english, re.I)
    reward = f"，最高可获 {amount.group(1)} 奖励" if amount else ""
    patterns = (
        (r"sepa.*(?:first.*deposit|deposit.*bonus|cashback)", "推出 SEPA 首充返现活动"),
        (r"(?:first|new user|newcomer|welcome).*(?:deposit|bonus|reward)", "推出新客充值奖励活动"),
        (r"(?:trading|trade).*(?:competition|challenge|showdown|tournament|campaign)", "推出交易挑战赛"),
        (r"(?:spot).*(?:airdrop)", "推出现货空投活动"),
        (r"(?:deposit).*(?:bonus|reward|cashback)", "推出充值奖励活动"),
        (r"(?:earn).*(?:apr|rates?|promotion)|(?:apr|rates?).*(?:earn)", "推出限时理财加息活动"),
        (r"(?:invite|referral).*(?:reward|bonus|campaign)", "推出邀请奖励活动"),
        (r"popular trading assets this week", "推出本周热门资产交易活动"),
    )
    for pattern, translated in patterns:
        if re.search(pattern, english, re.I):
            return f"{row['exchange']} {translated}{reward}"
    if row.get("exchange") == "Bitunix" and english == "December Special":
        detail = row.get("desc") or ""
        limit = re.search(r"up to\s+([\d,.]+\s*USDT)", detail, re.I)
        if "Deposit" in detail and "Trade" in detail and limit:
            return f"Bitunix 推出12月充值及交易奖励活动，最高可获 {limit.group(1)} 奖励"
    return ""


def link_key(link):
    parsed = urlsplit(link)
    path = re.sub(r"^/[a-z]{2}(?:-[a-z]{2,4})?(?=/)", "", parsed.path, flags=re.I)
    host = re.sub(r"^www\.", "", parsed.hostname or "")
    if host == "gate.io":
        host = "gate.com"
    if host == "mexc.com":
        match = re.fullmatch(r"/(?:announcements/(?:article/[^/]+-)?|support/articles/)(\d+)", path)
        if match:
            path = "/announcement/" + match[1]
    if host == "announcements.bybit.com":
        key = re.search(r"-(art[a-z0-9]+)$", path)
        if key:
            path = "/article/" + key[1]
    return host + path + ("?" + parsed.query if parsed.query else "")


def activity(row):
    source = row["source"].casefold() + " "
    url = row.get("source_url") or ""
    zh = chinese_title(row)
    en = row.get("en") or ""
    first = re.split(r"\n|。|！|？|!|\?\s", zh, maxsplit=1)[0].strip()
    original = (row.get("zh") or "").split("\n")[0]
    description = (row.get("desc") or "")[:1200]
    text = f"{first} {original} {en.splitlines()[0] if en else ''} {description}"
    summary_type = (((row.get("ai") or {}).get("summary") or {}).get("type"))
    if row.get("exchange") == "Bitunix" and re.search(
            r"after.party|vip night|conference|offline|co.hosts|recap|brand|first cfd event", en, re.I):
        return None
    if row.get("exchange") == "Bitunix" and re.search(
            r"wallet maintenance|to launch .*perpetual|to list |to delist |tick size|cash dividend settlement",
            en, re.I):
        return None
    category = (row.get("category") or "").casefold()
    dedicated = category in ("latest_activities", "latest-events", "competitions and promotions",
                             "activities", "official-activities", "activity-center")
    if EXCLUDED.search(text) or not (PROMOTION.search(text)
            or ((summary_type == "campaign" or dedicated) and CAMPAIGN.search(text))
            or (category == "activity-center" and first)):
        return None

    encoded = urlsplit(url)
    for name, (prefixes, domains, accounts) in EXCHANGES.items():
        link = owned_link(url, domains, accounts)
        if link:
            return name, first, link
        if (name == "Binance" and source.startswith(prefixes)
                and encoded.hostname == "api.eqn.news" and ARCHIVE.fullmatch(encoded.path)):
            return name, first, None
    return None


def collect(rows, delivered=()):
    groups = defaultdict(list)
    catalog = None
    unresolved = []
    seen = set(delivered)
    # Prefer the official announcement over an equivalent entry from a newswire.
    for row in sorted(rows, key=lambda item: (bool(item.get("official")), item["time"]), reverse=True):
        candidate = activity(row)
        if candidate is None:
            continue
        name, title, link = candidate
        if not link:
            if catalog is None:
                catalog = load_binance_catalog()
            link = catalog.resolve(row.get("en") or "")
        if not link or not title:
            unresolved.append({"id": str(row["no"]), "exchange": name, "time": row["time"],
                               "reason": "官方链接待核实" if not link else "中文摘要待补"})
            continue
        zh_key = normalize(title)
        en_key = normalize((row.get("en") or "").split("\n")[0])
        keys = {f"url:{link_key(link)}", f"title:{name}:{zh_key}"}
        if row.get("official"):
            keys.add(f"id:{row['no']}")
        if en_key:
            keys.add(f"title:{name}:{en_key}")
        duplicate = any(len(zh_key) >= 25 and SequenceMatcher(None, zh_key, other["zh_key"]).ratio() >= 0.97
                        for other in groups.get(name, ()))
        if not seen.intersection(keys) and not duplicate:
            seen.update(keys)
            groups[name].append({"title": title, "link": link, "zh_key": zh_key, "keys": sorted(keys),
                                 "id": str(row["no"]), "type": row.get("category"),
                                 "published": row["time"], "starts": row.get("activity_start"),
                                 "ends": row.get("activity_end"), "source": row["source"]})
    return groups, unresolved


def card_text(text):
    safe = escape(text, quote=False)
    return re.sub(r"([\\*`_~\[\]{}])", r"\\\1", safe)


def payload_for(start, end, groups, compact=False, checked=(), incomplete=()):
    total = sum(map(len, groups.values()))
    active = sum(bool(group) for group in groups.values())
    elements = [
        {"tag": "div", "text": {"tag": "lark_md", "content":
            f"**{total} 条活动 · {active} 家交易所**\n"
            f"{start:%m/%d %H:%M} — {end:%m/%d %H:%M}（北京时间）"}}
    ]
    if end - start > timedelta(days=1):
        elements.append({"tag": "note", "elements": [
            {"tag": "plain_text", "content": "周末回顾前 3 天；部分活动可能已在此前日报出现"}]})
    if any(datetime.fromisoformat(item["published"]) < start
           for group in groups.values() for item in group):
        elements.append({"tag": "note", "elements": [
            {"tag": "plain_text", "content": "含前一窗口补采的新增活动"}]})
    for name in EXCHANGES:
        activities = groups.get(name, ())
        if not activities:
            continue
        lines = [f"**{name} · {len(activities)} 条**"]
        for index, item in enumerate(activities, 1):
            title = item["title"].rstrip("。.!！")
            if compact:
                title = re.sub(r"\s*[（(]\s*20\d{2}-\d{2}-\d{2}\s*[）)]$", "", title)
                title = re.sub(r"[ \t]+", " ", title)
            link = item["link"].replace("(", "%28").replace(")", "%29")
            lines.append(f"{index}. {card_text(title)}。 [官方原文]({link})")
        elements.extend([{"tag": "hr"}, {"tag": "div", "text": {
            "tag": "lark_md", "content": ("\n" if compact else "\n\n").join(lines)}}])
    zero = [name for name in EXCHANGES if name in checked and not groups.get(name)]
    if zero:
        elements.extend([{"tag": "hr"}, {"tag": "note", "elements": [
            {"tag": "plain_text", "content": "已查无新增：" + "、".join(zero)}]}])
    uncertain = [name for name in EXCHANGES if name in incomplete and not groups.get(name)]
    if uncertain:
        elements.extend([{"tag": "hr"}, {"tag": "note", "elements": [
            {"tag": "plain_text", "content":
             "暂未检出：" + "、".join(uncertain) + "（来源未覆盖完整，不能确认无新增）"}]}])
    return {"msg_type": "interactive", "card": {
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue", "title": {
            "tag": "plain_text", "content": f"{TITLE}｜{end:%Y-%m-%d}"}},
        "elements": elements,
    }}


class Oversize(RuntimeError):
    pass


def encode_payload(payload, secret):
    if secret:
        stamp = str(int(time.time()))
        key = f"{stamp}\n{secret}".encode()
        payload = dict(payload, timestamp=stamp,
                       sign=base64.b64encode(hmac.digest(key, b"", hashlib.sha256)).decode())
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > 20_000:
        raise Oversize(f"日报超过 Lark 单条消息限制（{len(data)} 字节）")
    return data


@dataclass(frozen=True)
class Target:
    id: str
    url: str = field(repr=False)
    secret: str = field(repr=False)


def secret_array(value, variable):
    try:
        items = json.loads(value)
    except ValueError:
        raise RuntimeError(f"{variable} 必须是 JSON 数组") from None
    if not isinstance(items, list):
        raise RuntimeError(f"{variable} 必须是 JSON 数组")
    return items


def webhook_targets():
    configured = os.environ.get("LARK_WEBHOOK_URLS", "").strip()
    if not configured:
        raise RuntimeError("请在 GitHub Actions Secrets 中配置 LARK_WEBHOOK_URLS")
    urls = (secret_array(configured, "LARK_WEBHOOK_URLS")
            if configured.startswith("[") else configured.split())
    signing = os.environ.get("LARK_SIGNING_SECRETS", "").strip()
    secrets = (secret_array(signing, "LARK_SIGNING_SECRETS")
               if signing else [""] * len(urls))

    if not urls or len(urls) != len(secrets):
        raise RuntimeError("请配置至少一个 Webhook，且签名数组长度须与地址一致")
    targets = {}
    for index, (url, secret) in enumerate(zip(urls, secrets), 1):
        if not isinstance(url, str) or not re.fullmatch(
            r"https://open\.larksuite\.com/open-apis/bot/v2/hook/[\w-]+",
            url.strip(), re.ASCII
        ):
            raise RuntimeError(f"请检查第 {index} 个国际版 Lark Webhook 地址")
        if secret is not None and not isinstance(secret, str):
            raise RuntimeError(f"第 {index} 个 Lark 签名密钥须为字符串或 null")
        url = url.strip()
        target_id = hashlib.sha256(url.encode()).hexdigest()
        if target_id in targets:
            raise RuntimeError(f"第 {index} 个 Lark Webhook 地址重复")
        targets[target_id] = Target(target_id, url, secret or "")
    return targets


class Rejected(RuntimeError):
    """The server unambiguously declined the delivery."""


def send(url, payload, secret):
    for attempt in range(3):
        data = encode_payload(payload, secret)
        try:
            raw, status = http(url, data).rsplit(b"\n", 1)
        except TransportError as error:
            if error.code not in (5, 6, 7):
                raise
            if attempt == 2:
                raise Rejected(str(error)) from None
            print("Lark 尚未建立连接，等待后重试")
            time.sleep(2 ** (attempt + 1))
            continue
        except ValueError:
            raise RuntimeError("Lark 回执无法确认，保留待核实投递记录") from None
        if not re.fullmatch(rb"\d{3}", status):
            raise RuntimeError("Lark 回执无法确认，保留待核实投递记录")
        if status == b"429":
            code = 11232
        else:
            try:
                reply = json.loads(raw)
                code = int(reply.get("code", reply.get("StatusCode", -1)))
            except (ValueError, TypeError, AttributeError):
                raise RuntimeError("Lark 回执无法确认，保留待核实投递记录") from None
        if status == b"200" and code == 0:
            return
        if status in (b"200", b"429") and code == 11232 and attempt < 2:
            print("Lark 明确拒绝请求，等待后重试")
            time.sleep(2 ** (attempt + 1))
            continue
        if status.startswith(b"5") or code <= 0:
            raise RuntimeError("Lark 投递状态不明，保留待核实投递记录")
        raise Rejected(f"Lark 发送被拒绝（HTTP {int(status)}，业务码 {code}）")


def deliver_digest(state, receipt, targets):
    statuses = receipt["targets"]
    for target_id, record in statuses.items():
        label = f"群组 {record['position']}（{target_id[:10]}）"
        if record["status"] == "delivered":
            continue
        if record["status"] in ("pending", "uncertain"):
            print(f"{label} 上次投递待核实，已跳过")
            continue
        if target_id not in targets:
            print(f"{label} 已从配置中移除，已跳过")
            continue

        record.update(status="pending", attempts=record["attempts"] + 1,
                      updated_at=datetime.now(timezone.utc).isoformat())
        state.save()
        target = targets[target_id]
        try:
            send(target.url, receipt["payload"], target.secret)
        except Rejected as error:
            record.update(status="failed", error=str(error))
        except RuntimeError:
            record.update(status="uncertain", error="Lark 未返回可确认的送达回执")
        else:
            record["status"] = "delivered"
            record.pop("error", None)
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        state.save()
        print(f"{label} 投递状态 {record['status']}")

    delivered = sum(record["status"] == "delivered" for record in statuses.values())
    print(f"Lark 投递结果：{delivered}/{len(statuses)} 群组成功")
    if delivered != len(statuses):
        raise RuntimeError("部分 Lark 群组未确认收件，投递进度已保存")
    receipt["status"] = "delivered"
    receipt.pop("payload", None)
    state.save()


def run_time():
    run_id = os.environ.get("GITHUB_RUN_ID")
    if not run_id:
        return datetime.now(timezone.utc)
    run = github(f"actions/runs/{run_id}")
    return datetime.fromisoformat(run["created_at"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true", help="在 GitHub Actions 中投递日报")
    parser.add_argument("--dry-run", action="store_true", help="仅预览日报")
    args = parser.parse_args()
    if args.send and args.dry_run:
        parser.error("--send 和 --dry-run 不能同时指定")
    targets = webhook_targets() if args.send else {}
    if args.send:
        print(f"已加载 {len(targets)} 个 Lark 群组")
    start, end = window(run_time())
    state = DeliveryState()
    day = end.date().isoformat()
    days = state.data["days"]
    if args.send:
        receipt = days.get(day)
        if receipt:
            if receipt["status"] in ("delivered", "empty"):
                print("已经处理该日期的日报")
                return
            elif "targets" in receipt:
                print("使用已生成的日报，继续处理未完成的群组")
                deliver_digest(state, receipt, targets)
                return
            else:
                raise RuntimeError("当天旧版 Lark 投递状态待核实，停止重复发送")
        if state.legacy_sent(day):
            print("已经处理该日期的日报")
            return

    watermarks = state.data["watermarks"] if args.send else {}
    rows, successful = fetch_sources(start, end, watermarks)
    center = [item for item in rows if item.get("publication_basis") == "first_seen"]
    previous_ids = state.data.get("source_ids", {}).get("Bitunix:activity-center")
    seen_ids = {item["no"] for item in center}
    if previous_ids is None:
        print(f"Bitunix 活动中心建立基线：{len(seen_ids)} 条；没有发布时间，不作为当天新增")
        rows = [item for item in rows if item.get("publication_basis") != "first_seen"]
    else:
        rows = [item for item in rows if item.get("publication_basis") != "first_seen"
                or item["no"] not in previous_ids]
        print(f"Bitunix 活动中心首次发现：{len(seen_ids - set(previous_ids))} 条")
    groups, unresolved = collect(rows, delivered_keys_for_window(state, start, end) if args.send else ())
    for item in unresolved:
        print(f"{item['exchange']} {item['id']} {item['reason']}")
    count = sum(map(len, groups.values()))
    late = sum(datetime.fromisoformat(item["published"]) < start
               for group in groups.values() for item in group)
    print(f"保留活动 {count} 条，待验证 {len(unresolved)} 条，补采 {late} 条")

    if count:
        checked = successful.keys() - {item["exchange"] for item in unresolved}
        incomplete = EXCHANGES.keys() - checked
        payload = payload_for(start, end, groups, checked=checked, incomplete=incomplete)
        # Reserve room for the signature fields without storing any group's secret.
        signature_overhead = "size-check" if args.send else ""
        try:
            encode_payload(payload, signature_overhead)
        except Oversize:
            payload = payload_for(start, end, groups, compact=True, checked=checked,
                                  incomplete=incomplete)
            encode_payload(payload, signature_overhead)
        if not args.send:
            print(encode_payload(payload, "").decode())
            return
        keys = sorted({key for group in groups.values() for item in group for key in item["keys"]})
        days[day] = {"status": "pending", "keys": keys, "payload": payload,
                     "targets": {key: {"status": "queued", "attempts": 0, "position": position}
                                 for position, key in enumerate(targets, 1)}}
    else:
        print("无可推送的新增运营活动，跳过 Lark")
        if not args.send:
            return
        # An empty result with failed sources is not evidence of an empty day.
        # Leave the date open so a later scheduled run can recover missing data.
        if set(successful) >= set(FETCHERS) - {"Deepcoin"}:
            days[day] = {"status": "empty"}
        else:
            print("来源覆盖不完整，当天不标记为已处理；后续定时任务继续补查")

    for source, watermark in successful.items():
        previous = state.data["watermarks"].get(source)
        if previous is None or datetime.fromisoformat(previous) < end:
            state.data["watermarks"][source] = watermark
    state.data["unresolved"] = [x for x in state.data["unresolved"] + unresolved
                                if datetime.fromisoformat(x["time"]) >= end - timedelta(days=7)][-250:]
    if args.send and center:
        state.data.setdefault("source_ids", {})["Bitunix:activity-center"] = sorted(
            set(previous_ids or ()) | seen_ids)[-500:]
    cutoff = (end - timedelta(days=90)).date().isoformat()
    state.data["days"] = {key: val for key, val in days.items() if key >= cutoff}
    state.save()
    if count:
        deliver_digest(state, days[day], targets)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, KeyError) as exc:
        # Schema errors are reported by type to avoid leaking unexpected data.
        message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        raise SystemExit(message) from None

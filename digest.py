"""Fetch Equation News and publish one Lark digest per Beijing date."""
import argparse
import base64
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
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

BEIJING = timezone(timedelta(hours=8))
EQN = "https://api.eqn.news"
BINANCE = "https://www.binance.com"
TITLE = "交易所运营活动日报"
EXCHANGES = {
    "Binance": (("binance ", "binance."), ("binance.com",), ("binance", "binancewallet", "binancealpha")),
    "OKX": (("okx ",), ("okx.com",), ("okx", "okxweb3")),
    "Bybit": (("bybit ",), ("bybit.com",), ("bybit_official",)),
    "Gate": (("gate ", "gate.io "), ("gate.com", "gate.io"), ("gate", "gate_io")),
    "MEXC": (("mexc ",), ("mexc.com",), ("mexcofficial",)),
    "Bitget": (("bitget ",), ("bitget.com",), ("bitgetglobal",)),
}
PROMOTION = re.compile(
    r"空投|交易赛|竞赛|大赛|锦标赛|交易挑战|交易竞赛|瓜分|奖池|奖励|返现|返佣|"
    r"手续费(?:优惠|折扣|减免)|免(?:交易)?手续费|零(?:交易)?手续费|限时优惠|"
    r"签到|邀请计划|福利|认购|双币投资限时|"
    r"airdrop|competition|tournament|giveaway|prize pool|\brewards?\b|cashback|"
    r"zero[- ](?:trading[- ])?fee|fee[- ]free|fee discount|\blaunch(?:pool|pad)\b|"
    r"\bjumpstart\b|\bpoolx\b|\bpre[- ]tge\b|\bearn\b.*\bbonus\b", re.I
)
CAMPAIGN = re.compile(r"活动|campaign|promotion|event", re.I)
EXCLUDED = re.compile(
    r"活动结果|竞赛结果|获奖名单|奖励(?:已|已完成|发放完毕)|"
    r"winners? announcement|rewards? (?:have been |successfully )?distributed|"
    r"campaign results|competition results|系统维护|充提暂停|提现暂停|下架|"
    r"scheduled maintenance|delisting|暂停(?:充提|提现)", re.I
)
ARTICLE = re.compile(r"/en/support/announcement/detail/[0-9a-f]{32}$")
ARCHIVE = re.compile(r"/public/archive/bn-[\w-]+$")


def http(url, body=None):
    args = ["curl", "--silent", "--show-error", "--compressed",
            "--connect-timeout", "10", "--max-time", "25"]
    if body is None:
        args += ["--fail", "--retry", "2", "--retry-max-time", "45", "--", url]
    else:
        # Keep the webhook out of process arguments. A POST timeout is ambiguous.
        args += ["--config", "-", "-H", "Content-Type: application/json",
                 "--write-out", "\n%{http_code}"]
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
        raise RuntimeError(f"{service} 请求失败（curl {result.returncode}）")
    return result.stdout


def window(at):
    end = at.astimezone(BEIJING).replace(hour=9, minute=0, second=0, microsecond=0)
    if at < end:
        end -= timedelta(days=1)
    return end - timedelta(days=1), end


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
    raise RuntimeError("方程式新闻分页异常，无法确认完整的 24 小时窗口")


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


def activity(row):
    source = row["source"].casefold() + " "
    url = row.get("source_url") or ""
    zh = row.get("zh") or ""
    en = row.get("en") or ""
    first = re.split(r"\n|。|！|？|!|\?\s", zh, maxsplit=1)[0]
    text = f"{first} {en.splitlines()[0] if en else ''}"
    summary_type = (((row.get("ai") or {}).get("summary") or {}).get("type"))
    if (not re.search(r"[\u3400-\u9fff]", first) or EXCLUDED.search(text)
            or not (PROMOTION.search(text) or (summary_type == "campaign" and CAMPAIGN.search(text)))):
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


def collect(rows):
    groups = defaultdict(list)
    catalog = None
    missing = 0
    seen_urls = set()
    for row in rows:
        candidate = activity(row)
        if candidate is None:
            continue
        name, title, link = candidate
        if link is None:
            if catalog is None:
                catalog = load_binance_catalog()
            link = catalog.resolve(row.get("en") or "")
            if not link:
                missing += 1
                continue
        zh_key = normalize(title)
        en_key = normalize((row.get("en") or "").split("\n")[0])
        duplicate = any(
            zh_key == old_zh or (en_key and en_key == old_en)
            or (len(zh_key) >= 25 and SequenceMatcher(None, zh_key, old_zh).ratio() >= 0.96)
            for _, _, old_zh, old_en in groups[name]
        )
        if link not in seen_urls and not duplicate:
            seen_urls.add(link)
            groups[name].append((title, link, zh_key, en_key))
    return groups, missing


def payload_for(start, end, groups, missing):
    def line(value):
        return [{"tag": "text", "text": value}]

    content = [line(f"北京时间 {start:%m-%d %H:%M} 至 {end:%m-%d %H:%M}")]
    if not any(groups.values()):
        content.append(line("过去 24 小时未发现可核实官方原文的运营活动。"))
    for name in EXCHANGES:
        if groups.get(name):
            content.append(line(name))
        for title, link, _, _ in groups.get(name, ()):
            content.append(line("• " + title.rstrip("。.!！") + "。 ") +
                           [{"tag": "a", "text": "官方原文", "href": link}])
    if missing:
        content.append(line(f"另有 {missing} 条活动候选未能匹配官方原文。"))
    return {"msg_type": "post", "content": {"post": {"zh_cn": {
        "title": f"{TITLE}｜{end:%Y-%m-%d}", "content": content
    }}}}


def encode_payload(payload, secret):
    if secret:
        stamp = str(int(time.time()))
        key = f"{stamp}\n{secret}".encode()
        payload = dict(payload, timestamp=stamp,
                       sign=base64.b64encode(hmac.digest(key, b"", hashlib.sha256)).decode())
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > 20_000:
        raise RuntimeError(f"日报超过 Lark 单条消息限制（{len(data)} 字节）")
    return data


def webhook_url():
    url = os.environ.get("LARK_WEBHOOK_URL", "").strip()
    if not re.fullmatch(r"https://open\.larksuite\.com/open-apis/bot/v2/hook/[\w-]+", url, re.ASCII):
        raise RuntimeError("请配置国际版 Lark 的 LARK_WEBHOOK_URL")
    return url


def claim_day(tag):
    # Atomic GitHub ref creation prevents a rerun from sending a second copy.
    endpoint = f"repos/{os.environ['GITHUB_REPOSITORY']}/git"
    ref = f"tags/{tag}"
    result = subprocess.run(
        ["gh", "api", f"{endpoint}/refs", "-f", f"ref=refs/{ref}",
         "-f", f"sha={os.environ['GITHUB_SHA']}"], capture_output=True,
    )
    if result.returncode == 0:
        return True
    exists = subprocess.run(["gh", "api", f"{endpoint}/ref/{ref}"], capture_output=True)
    if exists.returncode == 0:
        return False
    raise RuntimeError("GitHub 无法登记日报日期，请检查 Actions 的仓库写权限")


def send(url, data):
    raw, status = http(url, data).rsplit(b"\n", 1)
    try:
        reply = json.loads(raw)
        code = int(reply.get("code", reply.get("StatusCode", -1)))
    except (ValueError, TypeError, AttributeError):
        raise RuntimeError("Lark 返回无法识别的回执，请检查群组") from None
    if status != b"200" or code != 0:
        raise RuntimeError(f"Lark 发送失败（HTTP {int(status)}，业务码 {code}）")


def run_time():
    if os.environ.get("GITHUB_EVENT_NAME") != "schedule":
        return datetime.now(timezone.utc)
    path = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    result = subprocess.run(["gh", "api", path, "--jq", ".created_at"], capture_output=True)
    if result.returncode:
        raise RuntimeError("无法读取 GitHub 定时任务的创建时间")
    return datetime.fromisoformat(result.stdout.decode().strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true", help="在 GitHub Actions 中投递日报")
    args = parser.parse_args()
    url = webhook_url() if args.send else None
    start, end = window(run_time())
    rows = list(fetch_news(start, end))
    groups, missing = collect(rows)
    payload = payload_for(start, end, groups, missing)
    data = encode_payload(payload, os.environ.get("LARK_SIGNING_SECRET", "") if url else "")
    count = sum(map(len, groups.values()))
    print(f"方程式新闻 {len(rows)} 条，保留活动 {count} 条，未匹配官方链接 {missing} 条")
    if url is None:
        print(data.decode())
    elif claim_day(f"lark-digest-{end:%Y-%m-%d}"):
        send(url, data)
        print("Lark 已确认接收日报（code=0）")
    else:
        print("已登记该日的日报发送，跳过重复投递")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, KeyError) as exc:
        # Schema errors are reported by type to avoid leaking unexpected data.
        message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        raise SystemExit(message) from None

"""One-time, idempotent delivery of the user-approved December 14 review."""
from datetime import datetime, timezone

from delivery_state import DeliveryState
from digest import Rejected, encode_payload, send, webhook_targets

REPORT_ID = "review-2026-12-14"
REPORT = [
    ("Binance", "合约任务瓜分 100,000 USDC；活动至 12 月 24 日 07:59（北京时间）", "https://www.binance.com/en/support/announcement/detail/2c2312d75ef946fd896d391214480012"),
    ("OKX", "ZETA 现货交易瓜分 3,000,000 ZETA；活动至 12 月 17 日 14:00", "https://www.okx.com/help/okx-zeta-trade-to-earn-trade-to-share-3-000-000-zeta"),
    ("Bybit", "Stock Buzz AI 赛季，最高 500,000 USDT 总奖励；活动至 12 月 31 日", "https://announcements.bybit.com/en/article/stock-buzz-ai-season-share-up-to-500-000-usdt--art392cb599e3b3/?category=latest_activities"),
    ("Gate", "SOXL、SOXS 交易挑战，65,000 USDT 奖池；活动至 12 月 25 日 16:00", "https://www.gate.com/zh/announcements/article/103271"),
    ("Bitget", "CandyBomb 第 21 期，110,000 USDT 奖池；活动至 12 月 18 日 00:00", "https://www.bitget.com/support/articles/12560603902865"),
    ("Bitget", "PoolX 锁仓 ETH，50,000 USDT 空投；活动至 12 月 18 日 18:00", "https://www.bitget.com/support/articles/12560603902872"),
    ("BingX", "圣诞许愿季，标称 1,000 万美元总奖池；活动至 2027 年 1 月 5 日", "https://bingx.com/en/support/articles/18432261007375"),
    ("KuCoin", "PROOF 年度合约大赛，150 万 USDT 总奖励；活动至 12 月 25 日 00:00", "https://www.kucoin.com/announcement/hk-PROOFTisTheSeasonAnnualFuturesContest"),
]


def payload():
    elements = []
    for name, title, url in REPORT:
        elements.append({"tag": "div", "text": {"tag": "lark_md",
                        "content": f"**{name}**｜{title} [官方原文]({url})"}})
    return {"msg_type": "interactive", "card": {
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue", "title": {"tag": "plain_text",
                   "content": "交易所竞品活动日报｜12 月 14 日"}},
        "elements": elements}}


def main():
    targets = webhook_targets()
    print(f"已加载 {len(targets)} 个 Lark 群组")
    message = payload()
    encode_payload(message, "size-check")
    state = DeliveryState()
    reports = state.data.setdefault("manual_reports", {})
    receipts = reports.setdefault(REPORT_ID, {})
    for index, (target_id, target) in enumerate(targets.items(), 1):
        receipt = receipts.get(target_id)
        if receipt and receipt["status"] == "delivered":
            print(f"群组 {index} 已发送，跳过")
            continue
        if receipt and receipt["status"] in ("pending", "uncertain"):
            raise RuntimeError(f"群组 {index} 上次发送结果待核实，停止重复发送")
        receipts[target_id] = {"status": "pending", "updated_at": datetime.now(timezone.utc).isoformat()}
        state.save()
        try:
            send(target.url, message, target.secret)
        except Rejected as error:
            receipts[target_id]["status"] = "failed"
            receipts[target_id]["error"] = str(error)
            state.save()
            raise
        except RuntimeError:
            receipts[target_id]["status"] = "uncertain"
            state.save()
            raise
        receipts[target_id]["status"] = "delivered"
        receipts[target_id]["updated_at"] = datetime.now(timezone.utc).isoformat()
        state.save()
        print(f"群组 {index} 投递状态 delivered")


if __name__ == "__main__":
    main()

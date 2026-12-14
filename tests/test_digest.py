from datetime import datetime, timezone
from io import StringIO
import json
import os
import unittest
from unittest.mock import Mock, patch

import digest
from delivery_state import DeliveryState
from official_sources import (bingx_notice_page, bitunix_center, fetch_gate,
                              fetch_kucoin, fetch_mexc, Page, paginate, row)


START = datetime.fromisoformat("2026-12-08T01:00:00+00:00")
END = datetime.fromisoformat("2026-12-09T01:00:00+00:00")
IN_WINDOW = "2026-12-08T11:32:51Z"
HOOK_A = "https://open.larksuite.com/open-apis/bot/v2/hook/example-a"
HOOK_B = "https://open.larksuite.com/open-apis/bot/v2/hook/example-b"


class DigestTests(unittest.TestCase):
    def test_bitunix_center_reads_real_card_fields_without_inventing_publication(self):
        html = ('<script>Object.assign(window.__custom__nuxt__payload,'
                '{"__welfare-campaign__activity-center-ongoing-list-page":'
                '{"records":[{"activityCode":"ACT42","activityName":"Popular Trading Assets This Week",'
                '"url":"/activity-static/popular-assets-1209","activityStatus":"ONLINE",'
                '"activityStartTime":"2026-12-08T10:00:00Z",'
                '"activityEndTime":"2026-12-15T23:59:59Z"}],"pages":1}});</script>')
        found = bitunix_center(Mock(return_value=html.encode()), END)
        self.assertEqual(found[0]["no"], "Bitunix:ACT42")
        self.assertEqual(found[0]["publication_basis"], "first_seen")
        self.assertEqual(found[0]["activity_start"], "2026-12-08T10:00:00Z")
        self.assertEqual(found[0]["source_url"],
                         "https://www.bitunix.com/activity-static/popular-assets-1209")

    def test_bitunix_english_reward_is_summarized_and_listing_is_excluded(self):
        reward = row("Bitunix", 1, "Bitunix SEPA Deposit Bonus: Get Cashback on Your First EUR Deposit",
                     "https://support.bitunix.com/hc/en-us/articles/1", IN_WINDOW,
                     "official-activities", desc="Deposit EUR to receive cashback.")
        listing = row("Bitunix", 2, "Bitunix to Launch ABCUSDT in Perpetual Futures",
                      "https://support.bitunix.com/hc/en-us/articles/2", IN_WINDOW,
                      "announcement", desc="Follow us for rewards and campaigns.")
        groups, missing = digest.collect([listing, reward])
        self.assertEqual(len(groups["Bitunix"]), 1)
        self.assertIn("首充返现", groups["Bitunix"][0]["title"])
        self.assertFalse(missing)

    def test_gate_api_pagination_and_timestamp(self):
        get = Mock(return_value={"data": {"total": 1, "list": [
            {"id": 1, "url": "/announcements/article/1", "title": "Gate 交易赛瓜分奖励",
             "release_timestamp": "1796729571", "cate_id": 32, "brief": "交易奖池"}]}})
        activity = fetch_gate(get, START, END)[0]
        self.assertEqual(activity["source_url"], "https://www.gate.com/announcements/article/1")
        self.assertEqual(activity["category"], "32")

    def test_mexc_recovers_known_missed_campaign(self):
        get = Mock(side_effect=[
            {"data": [{"id": 15425930840825, "name": "Latest Events"}]},
            {"data": {"pageCount": 1, "results": [
                {"id": 17827791540193, "routerUrl": "/announcements/17827791540193",
                 "title": "Build a Better MEXC: Share Your Ideas & Win Up to 2,100 USDT",
                 "createdAt": IN_WINDOW}]}},
            *[{"data": {"pageCount": 0, "results": []}} for _ in range(3)]
        ])
        groups, missing = digest.collect(fetch_mexc(get, START, END))
        self.assertFalse(missing)
        self.assertIn("2,100 USDT", groups["MEXC"][0]["title"])
        self.assertEqual(groups["MEXC"][0]["id"], "MEXC:17827791540193")

    def test_multilingual_and_persistent_dedup(self):
        source = row("MEXC", 42, "MEXC 推出交易赛，最高赢 100 USDT",
                     "https://www.mexc.com/announcements/42", IN_WINDOW)
        zh = row("MEXC", 420, "MEXC 新的交易競賽，領取 100 USDT 獎勵",
                 "https://www.mexc.com/zh-TW/announcements/article/trading-42", IN_WINDOW)
        groups, _ = digest.collect([source, zh])
        self.assertEqual(len(groups["MEXC"]), 1)
        resent, _ = digest.collect([zh], groups["MEXC"][0]["keys"])
        self.assertFalse(resent)

    def test_listing_with_reward_is_kept_but_regular_listing_is_excluded(self):
        regular = row("Gate", 2, "Gate 将上线 HELLO", "https://www.gate.com/announcements/article/2", IN_WINDOW)
        reward = row("Gate", 3, "Gate 上线 TEST 并举办交易赛，瓜分 1,000 USDT",
                     "https://www.gate.com/announcements/article/3", IN_WINDOW)
        groups, _ = digest.collect([regular, reward])
        self.assertEqual([x["id"] for x in groups["Gate"]], ["Gate:3"])

    def test_campaign_described_inside_listing(self):
        listing = row("Bybit", "art42", "上线 TESTUSDT 现货交易对",
                      "https://announcements.bybit.com/article/test-art42",
                      IN_WINDOW, desc="活动期间交易 TEST，符合条件的用户可瓜分 5,000 USDT 奖励。")
        groups, _ = digest.collect([listing])
        self.assertIn("5,000 USDT", groups["Bybit"][0]["title"])

    def test_migration_and_faq_are_not_campaigns(self):
        migration = row("Gate", 8, "Gate NFT 迁移至 Gate Layer 的公告",
                        "https://www.gate.com/announcements/article/8",
                        IN_WINDOW, desc="符合条件地址将按快照记录自动空投对应 NFT。")
        faq = row("OKX", 9, "P2P交易支持哪些法定货币？", "https://www.okx.com/help/faq",
                  IN_WINDOW, desc="商家交易享零手续费。")
        groups, _ = digest.collect([migration, faq])
        self.assertFalse(groups)

    def test_release_window_uses_publication_time(self):
        in_window = row("Gate", 1, "交易奖励", "https://www.gate.com/announcements/article/1",
                        IN_WINDOW, activity_start="2026-12-10T00:00:00Z")
        boundary = row("Gate", 2, "交易奖励", "https://www.gate.com/announcements/article/2", END.isoformat())
        self.assertEqual(paginate(lambda _: Page([in_window, boundary], False), START, END), [in_window])
        self.assertEqual(digest.window(datetime(2026, 12, 9, 1, 25, tzinfo=timezone.utc)),
                         (datetime.fromisoformat("2026-12-08T00:00:00+08:00"),
                          datetime.fromisoformat("2026-12-09T00:00:00+08:00")))

    def test_weekend_looks_back_three_complete_beijing_days(self):
        cases = (
            ("2026-12-12T01:00:00+00:00", "2026-12-09T00:00:00+08:00", "2026-12-12T00:00:00+08:00"),
            ("2026-12-13T01:00:00+00:00", "2026-12-10T00:00:00+08:00", "2026-12-13T00:00:00+08:00"),
            ("2026-12-14T01:00:00+00:00", "2026-12-13T00:00:00+08:00", "2026-12-14T00:00:00+08:00"),
            ("2026-12-14T00:59:00+00:00", "2026-12-10T00:00:00+08:00", "2026-12-13T00:00:00+08:00"),
        )
        for run, begin, end in cases:
            with self.subTest(run=run):
                self.assertEqual(digest.window(datetime.fromisoformat(run)),
                                 (datetime.fromisoformat(begin), datetime.fromisoformat(end)))

    def test_weekend_recap_can_repeat_previous_daily_activity(self):
        state = Mock()
        state.reserved_keys.return_value = {"id:Gate:42"}
        weekday_start, weekday_end = digest.window(datetime.fromisoformat("2026-12-14T01:00:00+00:00"))
        weekend_start, weekend_end = digest.window(datetime.fromisoformat("2026-12-13T01:00:00+00:00"))
        self.assertEqual(digest.delivered_keys_for_window(state, weekday_start, weekday_end), {"id:Gate:42"})
        self.assertEqual(digest.delivered_keys_for_window(state, weekend_start, weekend_end), ())

    @patch("digest.time.sleep")
    @patch("digest.http", side_effect=[b'{"code":11232}\n200', b'{"code":0}\n200'])
    def test_lark_retries_explicit_throttle(self, post, _sleep):
        digest.send("https://open.larksuite.com/test", {"msg_type": "post"}, "signing-key")
        self.assertEqual(post.call_count, 2)
        self.assertIn("sign", json.loads(post.call_args.args[1]))

    @patch("digest.http", return_value=b'bad response\n502')
    def test_ambiguous_result_is_not_retried(self, post):
        with self.assertRaises(RuntimeError):
            digest.send("https://open.larksuite.com/test", {"msg_type": "post"}, "")
        post.assert_called_once()

    def test_pending_delivery_is_reserved_without_marking_sent(self):
        with patch("delivery_state.os.environ", {}):
            state = DeliveryState()
        state.data["days"]["2026-12-09"] = {"status": "pending", "keys": ["url:example"]}
        self.assertEqual(state.reserved_keys(), {"url:example"})
        self.assertEqual(state.data["days"]["2026-12-09"]["status"], "pending")

    def test_bingx_decodes_embedded_announcement(self):
        data = [{"sections": 1, "articles": 2, "total": 3}, [], ["Reactive", 4], 1, [5],
                ["null", "articleId", 6, "title", 7, "createTime", 8],
                42, "BingX 限時空投", IN_WINDOW]
        raw = '<script type="application/json" id="__NUXT_DATA__">' + json.dumps(data) + '</script>'
        rows, total = bingx_notice_page(raw)
        self.assertEqual(total, 1)
        self.assertEqual(rows[0], {"articleId": 42, "title": "BingX 限時空投", "createTime": IN_WINDOW})

    def test_bingx_and_kucoin_campaigns_appear_in_daily_groups(self):
        bingx = row("BingX", 42, "BingX 交易賽瓜分 10,000 USDT",
                    "https://bingx.com/zh-tc/support/articles/42", IN_WINDOW, "latest-events")
        kucoin = row("KuCoin", 43, "KuCoin 年度合約大賽，瓜分 1,500,000 USDT",
                     "https://www.kucoin.com/announcement/contest-43", IN_WINDOW, "activities")
        groups, unresolved = digest.collect([bingx, kucoin])
        self.assertEqual(set(groups), {"BingX", "KuCoin"})
        self.assertFalse(unresolved)
        self.assertIn("BingX", digest.FETCHERS)
        self.assertIn("KuCoin", digest.FETCHERS)

    def test_card_section_and_only_checked_zero_sources(self):
        activity = row("Bitunix", 9, "空投 **活动**", "https://support.bitunix.com/hc/en-us/articles/9", IN_WINDOW)
        groups, _ = digest.collect([activity])
        payload = digest.payload_for(START, END, groups, checked={"Bitunix", "OKX", "Bybit", "Deepcoin"})
        self.assertEqual(payload["msg_type"], "interactive")
        elements = payload["card"]["elements"]
        self.assertIn("[官方原文](https://support.bitunix.com/hc/en-us/articles/9)", elements[2]["text"]["content"])
        self.assertIn(r"\*\*活动\*\*", elements[2]["text"]["content"])
        self.assertEqual(elements[-1]["elements"][0]["content"], "已查无新增：OKX、Bybit、Deepcoin")

    def test_card_separates_unverified_sources_from_checked_zero(self):
        activity = row("Gate", 7, "Gate 交易赛奖励", "https://www.gate.com/announcements/article/7",
                       IN_WINDOW)
        groups, _ = digest.collect([activity])
        card = digest.payload_for(START, END, groups, checked={"Binance", "Gate"},
                                  incomplete={"MEXC", "Bitunix", "Deepcoin"})
        notes = [part["elements"][0]["content"] for part in card["card"]["elements"]
                 if part["tag"] == "note"]
        self.assertEqual(notes, ["已查无新增：Binance",
                                 "暂未检出：MEXC、Bitunix、Deepcoin（来源未覆盖完整，不能确认无新增）"])

    def test_empty_digest_never_sends(self):
        state = Mock()
        state.data = {"days": {}, "watermarks": {}, "unresolved": []}
        state.legacy_sent.return_value = False
        state.reserved_keys.return_value = set()
        with patch("sys.argv", ["digest.py", "--send"]), patch.dict(os.environ, {"LARK_WEBHOOK_URLS": HOOK_A}, clear=True), \
                patch("digest.DeliveryState", return_value=state), patch("digest.fetch_sources", return_value=([], {})), \
                patch("digest.send") as send, patch("sys.stdout", new_callable=StringIO):
            digest.main()
        send.assert_not_called()
        state.save.assert_called_once()
        self.assertEqual(state.data["days"], {})

    def test_mexc_official_api_recovers_article_when_sections_fail(self):
        def get(url, as_json=False):
            if "api/v3/announcements" in url:
                return {"code": 0, "data": [{"totalPage": 1, "details": [
                    {"title": "MEXC Trading Competition: Win 100 USDT",
                     "url": "https://www.mexc.com/announcements/article/competition-42",
                     "postTime": 1796729571000}]}]}
            raise RuntimeError("HTTP 403")
        from official_sources import PartialCoverage
        with self.assertRaises(PartialCoverage) as context, patch("sys.stdout", new_callable=StringIO):
            fetch_mexc(get, START, END)
        self.assertEqual(context.exception.rows[0]["no"], "MEXC:42")


class MultiGroupDeliveryTests(unittest.TestCase):
    def test_legacy_single_group_is_ignored(self):
        with patch.dict(os.environ, {"LARK_WEBHOOK_URL": HOOK_A, "LARK_SIGNING_SECRET": "legacy"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "LARK_WEBHOOK_URLS"):
                digest.webhook_targets()

    def test_new_single_group_configuration(self):
        with patch.dict(os.environ, {"LARK_WEBHOOK_URLS": HOOK_B, "LARK_SIGNING_SECRETS": '["new"]',
                                     "LARK_WEBHOOK_URL": HOOK_A}, clear=True):
            target, = digest.webhook_targets().values()
        self.assertEqual((target.url, target.secret), (HOOK_B, "new"))
        self.assertNotIn(HOOK_B, repr(target))

    def test_multigroup_signatures_are_aligned_and_skip_legacy(self):
        with patch.dict(os.environ, {"LARK_WEBHOOK_URLS": f"{HOOK_A}\n{HOOK_B}",
                                     "LARK_SIGNING_SECRETS": '["one", null]',
                                     "LARK_WEBHOOK_URL": "unused"}, clear=True):
            first, second = digest.webhook_targets().values()
        self.assertEqual((first.url, first.secret), (HOOK_A, "one"))
        self.assertEqual((second.url, second.secret), (HOOK_B, ""))
        self.assertNotEqual(first.id, second.id)

    def test_invalid_configs_never_print_secret(self):
        for settings in (
            {"LARK_WEBHOOK_URLS": json.dumps([HOOK_A, HOOK_A])},
            {"LARK_WEBHOOK_URLS": json.dumps([HOOK_A, HOOK_B]), "LARK_SIGNING_SECRETS": '["one"]'},
            {"LARK_WEBHOOK_URLS": json.dumps([HOOK_A, 1])},
            {"LARK_WEBHOOK_URLS": json.dumps([HOOK_A]), "LARK_SIGNING_SECRETS": '{"bad":"secret"}'},
        ):
            with self.subTest(settings=settings), patch.dict(os.environ, settings, clear=True):
                with self.assertRaises(RuntimeError) as raised:
                    digest.webhook_targets()
                self.assertNotIn(HOOK_A, str(raised.exception))

    def test_resume_reuses_card_and_retries_only_failed_group(self):
        state = Mock()
        state.data = {"days": {}, "watermarks": {}, "unresolved": []}
        state.legacy_sent.return_value = False
        state.reserved_keys.return_value = set()
        news = row("Gate", 2, "交易赛奖励", "https://www.gate.com/announcements/article/2", IN_WINDOW)
        settings = {"LARK_WEBHOOK_URLS": json.dumps([HOOK_A, HOOK_B]), "LARK_SIGNING_SECRETS": '["one", "two"]'}
        with patch.dict(os.environ, settings, clear=True), patch("sys.argv", ["digest.py", "--send"]), \
                patch("digest.DeliveryState", return_value=state), patch("digest.run_time", return_value=END), \
                patch("digest.fetch_sources", return_value=([news], {"Gate": END.isoformat()})) as fetch, \
                patch("digest.payload_for", wraps=digest.payload_for) as build, \
                patch("digest.send", side_effect=[digest.Rejected("拒绝"), None, None]) as send, \
                patch("sys.stdout", new_callable=StringIO):
            with self.assertRaisesRegex(RuntimeError, "投递进度已保存"):
                digest.main()
            receipt = state.data["days"]["2026-12-09"]
            self.assertEqual([x["status"] for x in receipt["targets"].values()], ["failed", "delivered"])
            # Reordering the Secrets does not change which group was already sent.
            with patch.dict(os.environ, {"LARK_WEBHOOK_URLS": json.dumps([HOOK_B, HOOK_A]),
                                         "LARK_SIGNING_SECRETS": '["two", "one"]'}):
                digest.main()
            digest.main()
        self.assertEqual([call.args[0] for call in send.call_args_list], [HOOK_A, HOOK_B, HOOK_A])
        self.assertEqual([call.args[2] for call in send.call_args_list], ["one", "two", "one"])
        self.assertEqual(send.call_args_list[0].args[1], send.call_args_list[-1].args[1])
        self.assertEqual(receipt["status"], "delivered")
        self.assertNotIn("payload", receipt)
        self.assertNotIn(HOOK_A, json.dumps(state.data))
        fetch.assert_called_once()
        build.assert_called_once()

    def test_ambiguous_group_does_not_block_other_group_or_retry(self):
        with patch.dict(os.environ, {"LARK_WEBHOOK_URLS": json.dumps([HOOK_A, HOOK_B])}, clear=True):
            targets = digest.webhook_targets()
        receipt = {"status": "pending", "payload": {"msg_type": "interactive"},
                   "targets": {key: {"position": index, "status": "queued", "attempts": 0}
                               for index, key in enumerate(targets, 1)}}
        state = Mock()
        with patch("digest.send", side_effect=[RuntimeError("response unknown"), None]) as send:
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    digest.deliver_digest(state, receipt, targets)
        self.assertEqual(send.call_count, 2)
        self.assertEqual([x["status"] for x in receipt["targets"].values()], ["uncertain", "delivered"])

    @patch("digest.time.sleep")
    @patch("digest.http", side_effect=[digest.TransportError("open.larksuite.com", 7), b'{"code":0}\n200'])
    def test_retries_before_connection(self, post, _sleep):
        digest.send(HOOK_A, {"msg_type": "post"}, "")
        self.assertEqual(post.call_count, 2)


if __name__ == "__main__":
    unittest.main()

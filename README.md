# Lark 交易所运营活动日报

每天北京时间 09:00 汇总上一天 09:00 至当天 09:00 的运营活动。覆盖 Binance、OKX、Bybit、Gate、MEXC 和 Bitget。使用方程式新闻公开 REST API、Python 标准库和 GitHub 托管的 Ubuntu runner，无需 API Key、付费模型或常驻电脑。私有仓库的运行时间计入 GitHub Actions 免费额度。

日报纳入交易赛、空投、奖励、返现、手续费优惠、认购和 Launchpool 等活动。行情、社媒评论、普通上币和下架、维护、充提暂停和活动结果会被过滤。每个活动用一条中文标题式摘要，按交易所分组，使用官方公告或官方账号链接。重复链接、相同标题及高度相似的中文标题合并。

方程式新闻的币安存档链接使用英文原标题在币安官方活动目录中精确匹配。目录没有唯一匹配时，日报只显示相关候选的数量。覆盖取决于上游收录情况，关键词筛选与标题去重也可能漏掉数据。没有合格活动时会发一条空日报。

## GitHub 部署与验证

1. 将文件提交到 GitHub 仓库的默认分支并启用 Actions。
2. 在国际版 Lark 群组添加 Custom Bot。在 GitHub 的 **Settings → Secrets and variables → Actions** 新建仓库密钥 `LARK_WEBHOOK_URL`。若机器人开启签名，另设 `LARK_SIGNING_SECRET`。若启用关键词校验，可将 `交易所运营活动日报` 设为关键词。带固定 IP 白名单的机器人需要允许实际 runner 的来源。
3. 打开仓库 **Actions → Lark 交易所运营活动日报 → Run workflow**。默认只预览当期真实数据。勾选实发选项会投递当期日报，并占用当天唯一一次发送名额。查看运行日志中的 `code=0`，并检查目标群里的消息。
4. 检查下一次 `schedule` 事件及群消息。工作流在 UTC 01:00 排队，GitHub 可能延迟启动。汇总边界固定在北京时间 09:00。

每天的投递由仓库里的 `lark-digest-YYYY-MM-DD` 日期标签登记。登记在 Lark 请求之前完成，因此手动触发、重运行或并发任务不会投递第二份。若请求超时或 Lark 返回错误，先在群里确认当日确实未收到，再删除对应日期标签并在同一日报周期内重试。Webhook 请求超过 Lark 的 20 KB 上限时，工作流会失败，避免拆成多条或静默截断。

本地用 `python3 digest.py` 可以预览本期真实数据，无需任何密钥。

- [方程式新闻 API 文档](https://eqn.news/api-docs)
- [Lark 自定义机器人文档](https://open.larksuite.com/document/uAjLw4CM/ukTMukTMukTM/bot-v3/use-custom-bots-in-a-group)

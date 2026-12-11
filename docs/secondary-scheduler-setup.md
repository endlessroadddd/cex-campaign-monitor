# 独立定时兜底（Cloudflare Workers）

## 为什么加第二个调度器

GitHub 官方说明：Actions 的 **schedule** 事件在高负载时可能延迟；队列过载时，排队任务也可能被丢弃。因此，仅增加同一 GitHub 工作流里的定时表达式，无法对 GitHub 调度本身做故障隔离。

这个 Worker 使用 Cloudflare Cron Triggers 独立触发 GitHub 的 **workflow_dispatch**。北京时间 09:00、09:15、09:30、09:45 各触发一次；第一个成功处理当天日报后，已有的 **digest-state** 状态会让其余触发跳过，不会重复发群。GitHub 原有的 09:00 与每小时补检查也保留为另一层调度。

Worker 只负责定时启动现有 Actions，不采集新闻、不生成消息，也不保存 Lark Webhook。它在调用 GitHub API 失败时最多重试三次。

## 一次性部署

需要一个 Cloudflare 账户和一个单仓库、最小权限的 GitHub fine-grained PAT。PAT 仅需给 **endlessroadddd/cex-campaign-monitor** 仓库授予 **Actions: Read and write**，不要使用全账户或 classic PAT。这个 Token 存为 Cloudflare Worker Secret，不放进仓库、README、GitHub 源码或命令行参数。

1. 在 GitHub **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 创建 Token；资源所有者选 **endlessroadddd**，只勾选 **cex-campaign-monitor** 一个仓库，并授予 **Actions: Read and write**。
2. 在本目录运行 **npx wrangler login**，用 Cloudflare 账户授权 Wrangler。
3. 运行 **npx wrangler secret put GITHUB_DISPATCH_TOKEN**，在提示中粘贴刚创建的 PAT。
4. 运行 **npx wrangler deploy**。Cloudflare 控制台里应显示 Cron Trigger 0,15,30,45 1 * * *；它使用 UTC，即北京时间 09:00、09:15、09:30、09:45。
5. 在 Cloudflare Worker 的 **Logs / Observability** 中确认定时执行显示 **Workflow dispatched**；在 GitHub Actions 中确认出现由 **workflow_dispatch** 触发的运行。当天日报若已送达，工作流会按状态跳过，不会再发一条。

Token 的到期日建议设置为 90 天或组织允许的最长期限，并在到期前轮换。Cloudflare Worker 免费计划每天有 100,000 次请求额度；本 Worker 一天只触发四次。免费计划的账户 Cron Trigger 上限是 5 个，此 Worker 配置只占 1 个。

## 尚存限制

这增加了一个独立于 GitHub **schedule** 的免费触发源，但不是商业 SLA。Cloudflare 或 GitHub API 也可能发生故障；因此 Cloudflare 触发会重试，GitHub 自身的小时补检查仍保留。Lark 不可达或 GitHub 整体中断时，消息仍可能延迟。

## 参考文档

- [GitHub Actions schedule 事件](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
- [GitHub workflow_dispatch REST API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)
- [Cloudflare Workers Cron Triggers](https://developers.cloudflare.com/workers/configuration/cron-triggers/)
- [Cloudflare Workers 免费计划限制](https://developers.cloudflare.com/workers/platform/limits/)

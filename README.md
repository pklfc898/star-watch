# star-watch

监控 GitHub 账号 `pklfc898` 的**公开标星仓库**，发现**新 Release** 时通过 **PushPlus** 推送到微信。

- 仓库：Public，不存放任何 token；`PUSHPLUS_TOKEN` 只保存在 GitHub Actions Secrets 中。
- 运行环境：GitHub Actions（`ubuntu-latest` + Python 3.12），每 15 分钟检查一次，也支持手动触发。
- 监控范围：`/users/pklfc898/starred`（公开标星仓库），只检查 Release，不检查 commit / Issue / PR。
- 通知范围：新发布的 Release；草稿会被忽略，预发布版本会标注“（预发布）”。

## 文件说明

| 文件 | 作用 |
|---|---|
| `.github/workflows/star-watch.yml` | 定时触发、运行脚本、提交 `state.json` |
| `scripts/watch_stars.py` | 拉取公开标星列表、对比 Release、调用 PushPlus、更新状态 |
| `state.json` | 记录每个仓库已见过的 Release ID；首次为空，之后由 Actions 自动提交 |

## 首次运行逻辑

1. 第一次运行（`state.json` 为空）：只记录当前各个仓库的 Release ID 作为基线，**不会**把历史版本刷屏推送。
2. 以后每次运行：发现某个仓库出现了状态里没有的 Release ID，就推送一条微信通知，内容包含仓库名、版本号、标题和链接。
3. 通知发送成功后才写入新状态；如果 PushPlus 失败，本轮不会保存状态，下次运行会自动重试。
4. GitHub Actions 的 `schedule` 本身可能有几分钟到几十分钟延迟，这是 GitHub 平台的特性。

## 仓库配置

在仓库 **Settings → Secrets and variables → Actions → New repository secret** 添加：

| Secret 名称 | 是否必需 | 说明 |
|---|---|---|
| `PUSHPLUS_TOKEN` | 必需 | PushPlus 网站登录后获取的 token（微信扫码登录并关注公众号） |

无需 `GH_PAT`。Public 仓库的 Actions 不消耗私有仓库分钟数。

## 手机端说明（澎湃OS / 小米）

1. 微信内关注 PushPlus 公众号，并确认已绑定。
2. 系统设置里给微信开启通知权限、悬浮通知、锁屏通知。
3. 微信的省电策略设为“无限制”、允许自启动，并在最近任务里锁定后台。

## 手动测试

1. 打开仓库 **Actions → star-watch → Run workflow**，第一次运行建立基线。
2. 给任意一个已公开标星的仓库发布一个新 Release（或使用下方的方法手动触发一次测试）。
3. 再次运行工作流，或在下一轮定时触发后，微信应收到 PushPlus 通知。

本地只读预览（不推送、不写状态）：

```bash
API_TOKEN=你的只读token python scripts/watch_stars.py --dry-run
```

本地单元测试：

```bash
python -m unittest discover -s tests -v
```

## 状态与限制

- `state.json` 会公开记录你标星的公开仓库清单及最近见过的 Release ID；公开标星列表本身也可通过 GitHub API 查询。
- 每个仓库每轮只取最近 30 个 Release；若单轮新增超过 30 个 Release，较旧的会漏掉，正常情况下不会发生。
- 同一 Release 被编辑标题不会重复通知；新增预发布版本会通知并标注。
- GitHub API 触发限流时，本轮会停止继续查询并保留原有状态，已发现的新 Release 仍会尝试通知，剩余仓库在下一轮继续。
- 若公开标星仓库超过 60 天仓库本身无提交活动，GitHub 可能暂停定时工作流；在 Actions 页面手动 Run workflow 即可恢复。
- 定时任务不是实时监控；不建议把频率调到 5 分钟以下，GitHub 对短间隔的 `schedule` 本身也会做延迟或丢弃。

## 故障排查

- **Actions 里提示未配置 PUSHPLUS_TOKEN**：检查 Secret 名称是否完全一致，是否建在正确的仓库下。
- **推送失败**：查看 Actions 日志中 `[pushplus]` 相关输出；确认 token 未过期、公众号未取关。
- **Save state 步骤失败**：确认工作流文件中的 `permissions: contents: write` 未被改动，仓库 Settings → Actions → General 的 Workflow permissions 允许读写。
- **收不到微信通知**：先看 Actions 是否显示“已推送 N 条新 Release”，若已推送则检查微信/PushPlus 公众号的通知权限与省电策略。

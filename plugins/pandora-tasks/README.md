# pandora-tasks

Hermes 的 Pandora 任务板工具插件，走 Pandora Metis 服务的 `/rpc`（127.0.0.1:19020）。

## 登记的调用身份

Hermes 是 Metis 的登记调用方（Iris 登记表 M-20 事项读口 / M-21 事项写口），
只放行事项读（`item_list`，别名 `calendar_day_get`）与事项写（`item_op`）两组动作；
其余动作（登记位 M-05/M-08/M-17/M-18 与内部动作）一律 403 `METIS___E_IDENTITY_MISMATCH`。

入站凭证与服务令牌同源：`Authorization: Bearer $PANDORA_METIS_SERVICE_TOKEN`，
调用方身份靠 `X-Caller-System: hermes` 头（Metis 只采信白名单内的头值）。

## 工具

| 工具 | Metis 动作 | 说明 |
|---|---|---|
| `task_list` | `item_list` | 读任务板，按 kind 归三栏（schedule / todo / doing），可带 `date`（东八区 YYYY-MM-DD） |
| `task_create` | `item_op` create | 新建事项：todo（待办）/ task（任务）/ schedule（日程），可带 due_ts / start_ts |
| `task_update` | `item_op` update | 改标题、到期/开始时间，或推状态（doing / blocked） |
| `task_complete` | `item_op` complete | 置 done 并推一条 Psyche `upgrade/milestone` 事件（task XP 10 点，账本闸门日上限 15） |
| `task_cancel` | `item_op` cancel | 取消（终态不可复活） |

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `PANDORA_METIS_ENDPOINT` | `http://127.0.0.1:19020/rpc` | metisd 的 RPC 入口 |
| `PANDORA_METIS_SERVICE_TOKEN` | 无（必填） | Metis 服务令牌，与 agent-domain 同源 |
| `PANDORA_METIS_CALLER` | `hermes` | `X-Caller-System` 头值 |
| `PANDORA_METIS_OWNER` | `hermes` | 事项写口的 identity.owner_id |
| `PSYCHE_ENDPOINT` | `http://127.0.0.1:19070` | 完成事件投递的 Psyche 入口 |

## 状态机提示

事项七态：registered / ready / doing / blocked / done / canceled / expired。
新建后即 ready（未到期）。带执行体的任务须走 ready → doing → done：
先 `task_update(state="doing")`，完成时 `task_complete`（有执行成功回执可带 `receipt_success=true`）。
无执行体的待办可直接 `task_complete`。

## 启用

插件写在 `$HERMES_HOME/plugins/pandora-tasks/`，并在 `config.yaml` 的 `plugins.enabled`
列名（`hermes plugins enable pandora-tasks`），改完重启：

```
sudo -n -u hermes XDG_RUNTIME_DIR=/run/user/1004 systemctl --user restart hermes-gateway.service
```

# Viper

该项目会按固定间隔截取屏幕，读取提示词文件，并把截图和提示词发送给 LLM。所有运行配置都集中在项目根目录的 `.env` 中。

## 一键启动

1. 打开 `.env`。
2. 填写 `LLM_API_KEY`。
3. 在 Git Bash 中运行启动脚本。

默认启动微信问答推送流程：

```bash
uv run viper start
```

也可以使用封装相同命令的 Bash 脚本：

```bash
./start.sh
```

`viper` 不带参数时也等价于 `viper start`。

第一次运行前需要安装依赖：

```bash
uv sync
```

## .env 配置

```dotenv
# LLM 模型配置
LLM_API_KEY=你的Key
LLM_MODEL=LLM-flash
LLM_API_BASE_URL=https://api.LLM.com
LLM_DETAIL=original
LLM_MAX_TOKENS=2048
LLM_TIMEOUT_SECONDS=90

# 截图与提示词配置
PROMPT_FILE=prompts/screen_analysis.txt
OUTPUT_DIR=output
SCREENSHOT_ARCHIVE_DIR=captures/screenshots
QA_RECORDS_FILE=output/qa_records.json
SCREEN_CAPTURE_MODE=window
SCREEN_REGION=all
WINDOW_TITLE=
WINDOW_VISIBLE_FALLBACK=false
CAPTURE_DELAY_SECONDS=0

# 微信推送配置
WXBRIDGE_STATE_FILE=state/wechat_bridge.json
WXBRIDGE_QR_FILE=state/wechat_login_qr.png
WXBRIDGE_ACCOUNTS_DIR=state/wechat_accounts
WECHAT_TARGET_USER_ID=
WECHAT_PAIRING_TIMEOUT_SECONDS=300
WECHAT_ACCOUNT_PROBE_TIMEOUT_SECONDS=3
WECHAT_MESSAGE_DELAY_SECONDS=1

# 定时任务配置
SCHEDULE_INTERVAL_SECONDS=60
SCHEDULE_MAX_RUNS=0
SCHEDULE_RUN_ON_START=true
```

常用配置说明：

- `SCREEN_REGION=all`：截取全部显示器。
- `SCREEN_REGION=100,200,800,600`：从 `(100, 200)` 开始，截取 `800×600` 像素。
- `SCREEN_CAPTURE_MODE=window`：截取指定窗口；改为 `screen` 可截取屏幕区域。
- `WINDOW_TITLE=`：窗口标题匹配文本。窗口模式下留空会列出可见窗口供选择。
- `WINDOW_VISIBLE_FALLBACK=false`：默认禁止临时置顶窗口；只有设为 `true` 才启用可见区域兼容回退。
- `SCHEDULE_INTERVAL_SECONDS=60`：每轮结束后等待 60 秒再开始下一轮。
- `SCHEDULE_MAX_RUNS=0`：无限运行；设为正数则达到次数后自动退出。
- `SCHEDULE_RUN_ON_START=true`：启动后立即截图一次；设为 `false` 则先等待一个间隔。
- `CAPTURE_DELAY_SECONDS=3`：截图前等待 3 秒，适合先切换窗口。
- `SCREENSHOT_ARCHIVE_DIR=captures/screenshots`：所有截图统一保存到这个目录。
- `QA_RECORDS_FILE=output/qa_records.json`：每次成功问答追加到这个 JSON 文件的 `records` 数组。
- `WECHAT_TARGET_USER_ID=`：可选的绑定用户 ID；留空时由第一个给 Bot 发消息的微信账号完成绑定。
- `WECHAT_PAIRING_TIMEOUT_SECONDS=300`：等待微信扫码和会话绑定的最长时间。
- `WXBRIDGE_ACCOUNTS_DIR=state/wechat_accounts`：保存多个微信登录会话的目录。
- `WECHAT_ACCOUNT_PROBE_TIMEOUT_SECONDS=3`：启动时检测旧登录是否仍然有效的等待时间。
- `WECHAT_MESSAGE_DELAY_SECONDS=1`：每道题之间发送微信消息的间隔。

修改模型或调度配置后需要重启任务；提示词文件每一轮都会重新读取。

## 截取指定窗口

在 `.env` 中设置：

```dotenv
SCREEN_CAPTURE_MODE=window
WINDOW_TITLE=
```

启动 Viper 后会列出当前窗口，输入编号即可。选中窗口的句柄会在整个调度过程中复用，因此窗口被其他窗口遮挡时仍可截图；窗口标题发生变化也不会影响当前任务。

默认使用 Windows Graphics Capture 在后台静默抓取窗口，不会切换焦点或改变窗口层级。即使 Chromium/Electron 或硬件加速窗口无法使用旧式句柄截图，也不会自动置顶；后台捕获失败时只记录错误。只有显式设置 `WINDOW_VISIBLE_FALLBACK=true`，才允许临时置顶窗口后截取可见区域。

最小化窗口会标注“[已最小化]”。浏览器在最小化状态下可能停止向 Windows 提供新画面，此时默认流程不会恢复或跳转窗口，而是记录后台捕获失败。需要截图时请先手动恢复该窗口，但无需把它切到前台。

也可以填写标题片段实现自动匹配：

```dotenv
SCREEN_CAPTURE_MODE=window
WINDOW_TITLE=课程平台
```

如果多个窗口标题都包含该文本，Viper 会列出匹配结果供选择。窗口关闭或隐藏时，该轮会记录错误，不会回退为截取整个屏幕。

## 发送到微信

微信推送使用 WXBridge 的腾讯 iLink Bot 接口。每次运行 `viper start` 时，Viper 会先验证已保存的微信登录，并弹出一个账号选择窗口。每个有效账号会显示完整的微信用户 ID、Bot ID，以及“使用此微信账号”按钮，下方提供“重新扫码登录新的微信”。

- 点击有效旧账号后直接使用，不会显示二维码。
- 点击“重新扫码登录新的微信”后，同一个 UI 窗口会切换并直接显示二维码。
- 验证不通过的旧账号不会进入可选列表，但仍保留在状态文件中。
- 新登录成功的账号会保存在 `state/wechat_accounts/`，以后可以继续选择。
- WXBridge/iLink 不提供微信昵称读取接口，因此使用完整稳定 ID 区分账号，避免只凭尾部字符误选。
- 有效账号按最近使用时间倒序排列，最近一次使用的账号会显示“上次使用”标签。

重新扫码时：

1. Viper 在账号选择窗口中直接显示登录二维码。
2. 使用微信扫码确认，认证成功后 UI 窗口自动关闭。
3. 给 Bot 发送任意一条消息，完成 `user_id` 和会话凭证绑定。
4. 等待终端显示“微信绑定完成”。

绑定后，每轮截图问答中的每道题会作为一条独立微信消息发送，格式为：

```text
【第1题】
【问题】……
【答案】……
【解析】……
```

如果发送失败，消息会保存在 `state/wechat_bridge.json` 的待发送队列中，下一次运行时继续尝试。`WECHAT_TARGET_USER_ID` 留空时采用首次绑定策略；如果 Bot 可能收到其他人的消息，建议在首次绑定后把该字段设置为你的用户 ID，防止其他账号接管。

腾讯 iLink 限制包括：用户必须先给 Bot 发消息、会话凭证会过期、连续约 10 条消息未收到用户回复时可能被限流。遇到限流或凭证过期时，向 Bot 回复任意内容即可刷新会话。

## 输出文件

```text
captures/
└── screenshots/
    ├── 20261204_153000_123.png
    └── 20261204_153100_456.png

output/
├── qa_records.json
├── scheduler.log
└── 20261204_153000_123/
    ├── response.md
    └── metadata.json
```

模型被要求只返回结构化 JSON。每道题包含 `question`、`answer` 和 `analysis`，代码会再次检查解析内容，超过 50 个字符时截断到 50 个字符。`qa_records.json` 保存所有历史问答记录，截图路径统一指向 `captures/screenshots/`。

记录文件结构如下：

```json
{
  "version": 1,
  "records": [
    {
      "record_id": "20261204_153000_123456",
      "created_at": "2026-12-04T15:30:05+08:00",
      "screenshot": "D:\\Temp\\captures\\screenshots\\20261204_153000_123.png",
      "questions": [
        {
          "question": "从图片中识别出的问题",
          "answer": "问题的答案",
          "analysis": "不超过50个字符的简洁解析"
        }
      ]
    }
  ]
}
```

API Key 只保存在 `.env` 中，`.env` 已加入 `.gitignore`，不会被 Git 跟踪。不要将填写后的 `.env` 发给他人。

## 单次运行

单次运行同样读取 `.env`：

```bash
uv run viper-once
```

## 测试

```bash
uv run pytest
```

也可以直接使用标准库测试运行器：

```bash
uv run python -m unittest discover -s tests -v
```

截图可能包含私人信息、密码或其他敏感数据。运行前请限制截图区域，并确认这些内容允许发送给 LLM。

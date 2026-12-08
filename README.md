# Viper

定时截取窗口或屏幕区域，调用模型回答截图中的题目，可将结果推送到微信。

## 安装

Windows x64，Python 3.15。以下命令在 Git Bash 中运行。

```bash
git clone https://github.com/MyLiya46/Viper-quiz.git
cd Viper-quiz
```

任选一种环境。

### uv

```bash
uv sync --locked
```

### Conda

```bash
conda env create -f environment.yml
conda activate viper-quiz
```

如果 Git Bash 尚未初始化 Conda，在能运行 `conda` 的终端执行 `conda init bash`，然后重新打开 Git Bash。

### venv

```bash
python -m venv .venv
source .venv/Scripts/activate
python -m pip install -e .
```

## 配置

```bash
test -e .env || cp .env.example .env
```

填写 `.env` 中的 `LLM_API_KEY`、`LLM_API_BASE_URL` 和 `LLM_MODEL`。接收截图的模型接口需兼容 OpenAI Chat Completions，支持图片输入和 JSON 模式。

## 运行

| 环境 | 单次问答 | 定时问答并推送微信 |
| --- | --- | --- |
| uv | `uv run --locked viper-once` | `uv run --locked viper start` |
| Conda / venv（已激活） | `viper-once` | `viper start` |

首次使用微信模式时扫码登录，再给 Bot 发一条消息完成绑定。后续可复用 `state/wechat_accounts/` 中的会话。可通过 `WECHAT_TARGET_USER_ID` 指定接收账号。

## 截图与调度

- `SCREEN_CAPTURE_MODE=window` 使用窗口截图。`WINDOW_TITLE` 留空时手动选择，也可以填写标题片段。最小化窗口可能无法截图。
- `SCREEN_CAPTURE_MODE=screen` 使用屏幕截图。`SCREEN_REGION=all` 截取所有显示器，也可以用 `x,y,width,height` 限定范围。
- `SCHEDULE_INTERVAL_SECONDS` 是每轮结束后的等待时间。`SCHEDULE_MAX_RUNS=0` 表示持续运行，按 `Ctrl+C` 停止。
- 修改 `.env` 后重启。提示词 `prompts/screen_analysis.txt` 每轮重新读取。

## 输出

| 路径 | 内容 |
| --- | --- |
| `captures/screenshots/` | 截图 |
| `output/qa_records.json` | 历史问答 |
| `output/<运行时间>/` | 本轮的 `response.md` 和 `metadata.json` |
| `output/wechat_scheduler.log` | 微信模式日志 |

## 测试

uv 使用 `uv run --locked pytest`。已激活的 Conda 或 venv 使用 `python -m unittest discover -s tests`。

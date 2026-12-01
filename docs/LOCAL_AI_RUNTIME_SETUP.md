# 本地 AI 配置说明

## 运行方式

Financial Track 通过 OpenAI 兼容 HTTP API 调用已经运行的本地 AI 服务。模型安装、推理服务启动、CUDA 配置和
服务生命周期由独立的本地 AI 运行时负责；Financial Track 不会自行启动或关闭该服务。

确定性解析仍是银行流水、账单和订单处理的默认路径。只有明确启用 AI 的工作流，或规则解析无法识别且配置允许
回退时，才会连接本地 AI 服务。工作台启动、空闲和配置重载期间不会发送健康检查或测试对话。

## 配置入口

仓库根目录的 `AI.env` 是本机专用的 AI 配置文件，已由 `.gitignore` 排除，不应提交或复制到文档、日志和示例。
目前支持的变量为：

- `LLAMACPP_BASE_URL`：OpenAI 兼容服务地址；未设置时使用客户端默认值，也可在 `config.yaml` 中配置非私密默认值。
- `LLAMACPP_MODEL`：服务中已加载的模型标识；未设置时使用客户端默认值，也可在 `config.yaml` 中配置非私密默认值。
- `LLAMACPP_API_KEY`：服务需要鉴权时使用的令牌；留空表示不发送鉴权头。

配置优先级从高到低为：启动进程已有环境变量、`AI.env`、`common.env`、`config.yaml`、客户端内置默认值。
`AI.env` 只读取 `LLAMACPP_` 前缀的变量。连接超时、最大输出 token 和温度等可选参数也可使用相应的
`LLAMACPP_TIMEOUT_SEC`、`LLAMACPP_MAX_TOKENS` 和 `LLAMACPP_TEMPERATURE` 环境变量。

工作台只显示配置入口文件名和按需连接说明，不显示服务地址、令牌或本机模型路径。AI 自检输出连接与模型是否
可用的布尔状态，不输出地址、密钥或模型服务返回的模型路径。

## 接口要求

外部服务需要提供：

- `GET /health`
- `GET /v1/models`
- `POST /v1/chat/completions`

订单截图和 PDF 页面识别还要求服务及模型支持 OpenAI 兼容的图片 data URL 输入。接口与运行时约定见
[`EXTERNAL_AI_SERVICE.md`](EXTERNAL_AI_SERVICE.md)。

## 验证

先在独立的本地 AI 运行时中启动服务，再从项目根目录运行：

```powershell
python flows/ai_self_check.py --no-chat
python flows/ai_self_check.py --prompt "请直接回答两个字：可用" --max-tokens 32
```

服务不可用时，项目只报告连接失败，不会创建、重启或关闭外部进程。AI 服务端日志由运行时自行管理；Financial
Track 的应用日志使用根目录 `logging_config.py`，并按统一日志规则处理。

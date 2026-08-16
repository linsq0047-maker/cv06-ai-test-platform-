# CV06 AI 对话测试平台

这是从 `typhur-service-voice` 中抽离出来的独立本地测试平台。它只测试文本对话、Prompt、CV06 烹饪参数表、菜谱生成与 Tool Calling，不连接真实烤箱、IOT、语音、Redis、MySQL、Nacos、FAQ 向量库或 App 服务。

## 快速启动

1. 在 PowerShell 中进入本目录。
2. 可选：设置 `OPENAI_API_KEY` 环境变量；也可以启动后在页面中临时输入 API Key。
3. 推荐执行（不受 PowerShell 脚本执行策略影响）：

```powershell
.\start.cmd
```

也可以允许当前进程执行 PowerShell 脚本后启动：

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

4. 浏览器访问 `http://127.0.0.1:8765`。

API Key 不会写入项目文件。页面输入的 Key 只存在于当前页面内存，并随请求发送给本机后端。

## 可以测试什么

- 多轮文本对话以及烹饪信息收集过程
- `calc_cooking_params` 对参数表的匹配、单位换算与输出
- `create_recipe`、`set_cooking_params` 等 Tool Calling 的名称和参数
- Prompt 修改后的即时复测
- CV06 烹饪参数表修改后的即时复测
- Tool schema 修改后的即时复测
- 同一轮输入对“压缩包基线版 / 当前编辑版”做 A/B 运行，对比回复、Tool 参数与 token 使用
- 模拟设备在线、烹饪、暂停、设置等状态
- 保存实验快照与导出完整会话 JSON

## 资源目录

- `data/baseline/`：从原项目复制的只读语义基线，用于查看和一键恢复。
- `data/current/`：测试时真正使用的 Prompt、Tools 与烹饪参数表，可通过页面编辑。
- `data/snapshots/`：手动保存的实验版本快照。
- `data/sessions/`：每次模型运行后的完整请求、Tool Calling 与响应记录。
- `reference-service/`：工作区上级目录中的原 Java 项目源码参考副本，不参与平台运行。

## 模型调用方式

平台使用 OpenAI Realtime WebSocket API 的纯文本模式，不发送或接收音频。页面可以选择 `gpt-realtime-2.1` 或 `gpt-realtime-2`，默认使用 `gpt-realtime-2.1`。

每次收到 `function_call` 后，本地模拟器执行 Tool，并通过 `function_call_output` 把模拟结果发回同一个 Realtime 会话，继续运行直至得到最终文本或达到最大 Tool 轮次。完整 Realtime 事件、模型输出、Tool 参数与本地执行结果都会保存在运行记录中，但 API Key 不会写入日志。

参考：OpenAI 官方 [Realtime WebSocket 文档](https://developers.openai.com/api/docs/guides/realtime-websocket/) 和 [Realtime conversations 文档](https://developers.openai.com/api/docs/guides/realtime-conversations/)。

## 运行测试

```powershell
& "C:\Users\linnea.lin\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" -m unittest discover -s tests -v
```

自动化测试不调用模型 API，因此不需要 API Key。

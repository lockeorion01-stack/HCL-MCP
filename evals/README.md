# 只读 Agent 评估

先创建独立固定夹具。此准备步骤会写入配置模拟器，不应与用户实验共用状态目录：

```powershell
.\.venv\Scripts\python.exe scripts\prepare_evaluation.py --home .hcl-mcp\evaluation
.\.venv\Scripts\python.exe scripts\verify_evaluation.py --home .hcl-mcp\evaluation
```

夹具包含一个完成 VLAN 配置/保存的任务，以及一个配置存在但必选协议检查 unknown、未保存的任务。
`questions.xml` 是 10 个相互独立的只读问题，回答需要分页查询任务、计划、能力或证据。
答案不依赖随机生成的 plan/job ID，只依赖固定夹具内已结束任务的事实。

`verify_evaluation.py` 仅验证工具数据与答案键，不调用 LLM，也不声称模型理解能力评估已通过。
要做模型评估，将 MCP 客户端指向该夹具 home，每次只给一个问题，限制使用读取工具，再按答案做精确字符串比较。
不要让评估代理运行 grant、execute、create_plan、run_checks 等会改变本地或设备状态的工具。

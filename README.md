# 机场建模助手

机场运行与保障工作台。建模视图包含运行逻辑、任务、飞机、保障系统和保障作业。可在运行逻辑泳道图中新增管理岗位，调整任务排序、选机和保障工作分配。保障作业可为飞行后检查、预防性维修、再次出动准备和飞行后保障配置工序。仿真视图支持批量推演、指标统计、按样本回放和逐条删除实验记录。模型、实验参数、实验历史和两个助手的对话保存在本地工作区。

## 本地运行

需要 Python 3.10+ 和 Node.js 24。

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

浏览器打开 http://localhost:8000/。仅使用建模表单和仿真时无需 Pi。使用聊天助手时，需安装 Pi CLI 并在其本地配置中设置可用的 Provider 和模型。应用从 `.env` 中读取 `RFA_LLM_PROVIDER`、`RFA_LLM_MODEL` 和可选的 Pi 路径。若服务端口变化，同步修改 `RFA_API_BASE_URL`，Pi 使用该地址调用同一个后端。参见 [.env.example](.env.example)。

## Pi 工具

| 助手 | 工具和权限 |
| --- | --- |
| 模型开发 | `get_airport_model` 读取模型、版本和 Schema。用户明确要求变更时，`update_airport_model` 可新增管理岗位、编辑岗位规则及其他模型参数，编译通过后应用。属性面板的「助手填参」仍生成待确认草稿。 |
| 实验分析 | `get_airport_model` 只读模型。`get_airport_experiment` 和 `configure_airport_experiment` 读取或保存随机种子、样本量与回放开关。`run_airport_simulation` 使用已应用模型和已保存设置运行批次。`list_airport_runs` 与 `get_airport_results` 为解读提供已保存指标和可分页查询的样本事件。明确指定实验时，`delete_airport_run` 删除该记录及其样本回放。 |

例如，对模型开发助手说「把 PATROL 的飞行时长改为 5 分钟并应用」。对实验分析助手说「用种子 2026，运行 100 个样本并记录回放，解读可用度和出动架次率」，或「删除实验 2」。

Pi 进程按角色加载工具。后端把每次调用绑定到当前请求、角色和工作区，并在写入模型时检查版本。

## 新建管理岗位

可以直接对模型开发助手说「新增并应用运行协调岗，负责协调派飞和地面保障。按派飞窗口剩余时间安排任务，最早截止优先，权重 2。合格飞机中准备时间短的优先，权重 1。保障队列中维修与验收加 8 分，短作业优先，每分钟减 1 分。」

也可以在「建模 → 运行逻辑」点「新增管理岗位」。填写名称和职责，按每项职责添加规则，选择输出决策、输入数据和权重，再点「应用草稿」。点击已有岗位可修改、停用或移除。岗位职责用于说明，实际分配由规则决定。多个岗位可共同影响同一决策。

在「仿真」勾选「记录回放」后运行，选择样本并点击岗位泳道，可筛选该岗位参与的打分记录。结合「锁定飞机」「调整作业排程」与「班组开工」事件核对实际执行结果。历史回放使用实验当时的岗位和参数。规则、约束和计算示例见 [建模与指标口径](docs/airport-batch-ir.md)。

## 助手会话

两个助手分别维护自己的会话列表。在各自的输入框提交以下命令，也可通过「会话」按钮打开列表。

- `/new` 新建空白对话。已有会话可在列表中继续。
- `/sessions` 查看并切换已保存的对话，包含归档记录。
- `/archive` 归档当前对话，切换到最近的未归档对话。没有其他未归档对话时会打开空白对话。归档会话可在列表中查看。

刷新页面会恢复选中的会话。工作区模型、实验和回放由同一工作区共享。

## 代码入口

- `app/airport/` 管理工作区、模型、实验设置和实验历史。
- `app/simulation/` 编译和运行机场模型。
- `app/agent/` 管理 Pi 会话和机场工具的后端权限。`.pi/extensions/airport-tools.ts` 注册工具。
- `frontend/src/components/Airport*.jsx` 实现工作台和两种助手。

```sh
python -m pytest
npm --prefix frontend test
```

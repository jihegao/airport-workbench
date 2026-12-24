import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.agent.session import AgentSessionManager
from app.config import get_settings
from app.main import create_app


class FakePi:
    def __init__(self, *, session_id, tool_session_id, tool_token, on_event, **_):
        self.conversation_id = session_id
        self.tool_session_id = tool_session_id
        self.tool_token = tool_token
        self.on_event = on_event
        self.prompt_text = ""

    async def start(self):
        pass

    async def prompt(self, text):
        self.prompt_text = text

    async def close(self):
        pass

    async def abort(self):
        pass


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def workspace(http):
    response = http.post("/api/airport/workspaces")
    assert response.status_code == 201, response.text
    return response.json()


class Assistant:
    def __init__(self, http, manager, token):
        self.http = http
        self.headers = auth(token)
        response = http.post("/api/agent/sessions", headers=self.headers)
        assert response.status_code == 200, response.text
        self.session = manager.get_session(response.json()["session_id"])
        self.url = f"/api/agent/sessions/{self.session.session_id}"
        self.pi = self.session.client

    def message(self, body):
        return self.http.post(f"{self.url}/messages", headers=self.headers, json=body)

    def tool(self, name, status=200, *, headers=None, **params):
        response = self.http.post(
            f"{self.url}/tools", headers=headers if headers is not None else auth(self.pi.tool_token),
            json={"tool": name, **params},
        )
        assert response.status_code == status, response.text
        return response.json()

    def settle(self, text):
        self.http.portal.call(self.pi.on_event, {
            "type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        })
        self.http.portal.call(self.pi.on_event, {"type": "agent_settled"})


@pytest.fixture
def setup(tmp_path):
    settings = replace(get_settings(), data_dir=tmp_path, agent_session_dir=tmp_path / "pi")
    manager = AgentSessionManager(settings, client_factory=FakePi)
    with TestClient(create_app(settings=settings, agent_manager=manager)) as http:
        tokens = workspace(http)["tokens"]
        yield http, manager, settings, tokens


def test_pi_edits_models_and_runs_persisted_experiments(setup):
    http, manager, settings, tokens = setup
    modeler = Assistant(http, manager, tokens["model_development"])
    analyst = Assistant(http, manager, tokens["experiment_analysis"])
    assert modeler.message({"message": "把 PATROL 飞行时长改为 5 分钟"}).status_code == 202
    baseline = modeler.tool("get_airport_model")
    assert "dispatch_window_end" in baseline["schema"]["$defs"]["AirportTask"]["properties"]
    edited = modeler.tool(
        "update_airport_model", revision=baseline["revision"], task_changes={"PATROL": {"flight_minutes": 5}},
    )
    assert edited["model"]["tasks"][0]["flight_minutes"] == 5
    assert edited["model"]["tasks"][1] == baseline["model"]["tasks"][1]
    assert any(event["type"] == "airport_model_applied" for event in modeler.session.events)

    assert analyst.message({"message": "配置 2 个样本记录回放，运行并解读结果"}).status_code == 202
    analyst.tool("configure_airport_experiment", changes={"random_seed": 10, "sample_count": 2, "record_replay": True})
    analyst.tool("configure_airport_experiment", changes={"sample_count": 1001}, status=422)
    batch = analyst.tool("run_airport_simulation")
    assert batch["settings"] == {"random_seed": 10, "sample_count": 2, "record_replay": True}
    assert analyst.tool("list_airport_runs")[0]["id"] == batch["id"]
    result = analyst.tool("get_airport_results", sample_index=2, event_limit=2)
    assert result["id"] == batch["id"] and result["sample"]["index"] == 2
    assert result["settings"] == batch["settings"]
    events = result["replay"]
    assert len(events["events"]) == events["next_offset"] == 2
    page = analyst.tool("get_airport_results", run_id=batch["id"], sample_index=2, event_offset=2)
    assert page["replay"]["events"][0]["seq"] > events["events"][-1]["seq"]
    assert http.get(f"/api/airport/batches/{batch['id']}", headers=analyst.headers).json()["metrics"] == batch["metrics"]
    assert [event["type"] for event in analyst.session.events if event["type"].startswith("airport_")] == [
        "airport_user_message", "airport_experiment_configured", "airport_batch_completed",
    ]
    modeler.settle("已更新飞行时长。")
    analyst.settle("已完成推演。")

    with TestClient(create_app(settings=settings)) as reopened:
        state = reopened.get("/api/airport/workspaces/current", headers=analyst.headers).json()
        assert state["scenario"]["tasks"][0]["flight_minutes"] == 5
        assert state["experiment_settings"] == batch["settings"]
        assert state["model_revision"] == edited["revision"]
        for assistant, expected in [(modeler, "已更新飞行时长。"), (analyst, "已完成推演。")]:
            messages = reopened.get("/api/agent/airport-conversation", headers=assistant.headers).json()["messages"]
            assert [message["role"] for message in messages] == ["user", "assistant"]
            assert messages[-1]["text"] == expected


def test_tool_access_is_bound_to_session_workspace_and_role(setup):
    http, manager, _, tokens = setup
    modeler = Assistant(http, manager, tokens["model_development"])
    analyst = Assistant(http, manager, tokens["experiment_analysis"])
    other_token = workspace(http)["tokens"]["experiment_analysis"]
    outsider = Assistant(http, manager, other_token)
    modeler.tool("get_airport_model", status=409)
    for assistant in (modeler, analyst, outsider):
        assert assistant.message({"message": "运行测试请求"}).status_code == 202

    modeler.tool("get_airport_model", headers=modeler.headers, status=401)
    modeler.tool("get_airport_model", headers=auth(analyst.pi.tool_token), status=401)
    modeler.tool("run_airport_simulation", status=403)
    analyst.tool("update_airport_model", status=403, revision="a" * 64, changes={"crew_id": "other"})
    run = analyst.tool("run_airport_simulation")
    outsider.tool("get_airport_results", run_id=run["id"], status=404)
    analyst.tool("get_airport_results", run_id=run["id"], sample_index=1, status=404)
    assert http.post("/api/agent/sessions").status_code == 401
    assert http.post(f"{modeler.url}/messages", headers=analyst.headers, json={"message": "检查"}).status_code == 403
    assert http.post("/api/airport/batches", headers=modeler.headers, json={}).status_code == 403


def test_pi_management_roles_edit_only_the_current_model_and_replay_uses_saved_rules(setup):
    http, manager, settings, tokens = setup
    modeler = Assistant(http, manager, tokens["model_development"])
    analyst = Assistant(http, manager, tokens["experiment_analysis"])
    position = {
        "id": "M1", "name": "值班调度", "responsibility": "优先处理临近派飞窗口的任务并减少准备时间",
        "rules": [
            {"input": "window_remaining", "output": "task_order"},
            {"input": "preparation_minutes", "output": "aircraft_selection", "weight": 2},
            {"input": "job_kind", "output": "support_order", "job_kind": "check", "weight": 3},
        ],
    }
    assert modeler.message({"message": "新建值班调度岗并应用"}).status_code == 202
    assert "add_management_roles" in modeler.pi.prompt_text
    initial = modeler.tool("get_airport_model")
    assert initial["model"]["management_roles"] == []
    assert "management_roles" in initial["schema"]["properties"]
    add = {"revision": initial["revision"], "add_management_roles": [position]}
    assert analyst.message({"message": "读取管理岗位和运行结果"}).status_code == 202
    analyst.tool("update_airport_model", **add, status=403)
    modeler.tool("update_airport_model", **add, changes={"management_roles": []}, status=422)
    applied = modeler.tool("update_airport_model", **add)
    saved = applied["model"]["management_roles"]
    assert saved[0]["name"] == "值班调度" and saved[0]["enabled"]
    assert applied["model"]["tasks"] == initial["model"]["tasks"]
    assert applied["model"]["aircraft"] == initial["model"]["aircraft"]
    assert [e["data"]["revision"] for e in modeler.session.events if e["type"] == "airport_model_applied"] == [
        applied["revision"],
    ]
    revision = applied["revision"]
    modeler.tool("update_airport_model", revision=revision, add_management_roles=[position], status=422)
    for changes in ({"M2": {"name": "未知"}}, {"M1": {"id": "M2"}}, {"M1": {"rules": []}}):
        modeler.tool("update_airport_model", revision=revision, management_role_changes=changes, status=422)
    disable = {"management_role_changes": {"M1": {"enabled": False}}}
    modeler.tool("update_airport_model", revision=initial["revision"], **disable, status=409)
    assert analyst.tool("get_airport_model")["revision"] == revision
    analyst.tool("configure_airport_experiment", changes={"record_replay": True})
    batch = analyst.tool("run_airport_simulation")
    modeler.settle("已应用")
    assert modeler.message({"message": "停用", "airport_display_message": "填参"}).status_code == 202
    modeler.tool("update_airport_model", revision=revision, **disable, status=403)
    modeler.settle("草稿")
    assert modeler.message({"message": "停用值班调度岗"}).status_code == 202
    edited = modeler.tool("update_airport_model", revision=revision, **disable)
    assert edited["model"]["management_roles"] == [{**saved[0], "enabled": False}]
    result = analyst.tool("get_airport_results", run_id=batch["id"], sample_index=1, event_limit=100)
    assert result["model"]["management_roles"] == saved
    decisions = [event["data"] for event in result["replay"]["events"] if event["event_type"] == "management_decision"]
    assert {decision["output"] for decision in decisions} == {"task_order", "aircraft_selection", "support_order"}
    assert all(decision["role_ids"] == ["M1"] for decision in decisions)
    with TestClient(create_app(settings=settings)) as reopened:
        current = reopened.get("/api/airport/workspaces/current", headers=modeler.headers).json()
        assert current["scenario"]["management_roles"] == edited["model"]["management_roles"]
        record = reopened.get(f"/api/airport/batches/{batch['id']}", headers=analyst.headers).json()
        assert record["scenario"]["management_roles"] == saved


def test_drafts_cannot_write_and_invalid_or_stale_edits_leave_model_intact(setup):
    http, manager, _, tokens = setup
    modeler = Assistant(http, manager, tokens["model_development"])
    assert modeler.message({"message": "填参", "airport_display_message": "只填写草稿"}).status_code == 202
    loaded = modeler.tool("get_airport_model")
    modeler.tool("update_airport_model", revision=loaded["revision"], changes={"crew_id": "DEMO"}, status=403)
    modeler.settle("草稿")
    assert modeler.message({"message": "确认修改"}).status_code == 202
    modeler.tool("update_airport_model", revision=loaded["revision"], changes={"blocks": []}, status=422)
    modeler.tool("update_airport_model", revision=loaded["revision"], task_changes={"PATROL": {"flight_minutes": 0}}, status=422)
    modeler.tool("update_airport_model", revision=loaded["revision"], changes={"crew_id": "DEMO"})
    modeler.tool("update_airport_model", revision=loaded["revision"], changes={"crew_id": "STALE"}, status=409)

    response = http.put(
        "/api/airport/model", json=loaded["model"], headers={**modeler.headers, "If-Match": loaded["revision"]},
    )
    assert response.status_code == 409
    assert modeler.tool("get_airport_model")["model"]["crew_id"] == "DEMO"
    assert modeler.message({"message": "重复请求"}).status_code == 409


def test_selected_sample_is_visible_to_pi_and_tools_use_that_selection(setup):
    http, manager, _, tokens = setup
    analyst = Assistant(http, manager, tokens["experiment_analysis"])
    response = http.post("/api/airport/batches", json={"sample_count": 2, "record_replay": True}, headers=analyst.headers)
    batch = response.json()
    selected = {"airport_run_id": batch["id"], "airport_sample_index": 2}
    assert analyst.message({"message": "解读选中回放", **selected}).status_code == 202
    assert batch["id"] in analyst.pi.prompt_text and "样本序号为 2" in analyst.pi.prompt_text
    assert analyst.tool("get_airport_results")["sample"]["index"] == 2
    analyst.settle("完成")


def test_pi_deletes_one_workspace_experiment_by_id_and_notifies_browser(setup):
    http, manager, settings, tokens = setup
    analyst = Assistant(http, manager, tokens["experiment_analysis"])
    modeler = Assistant(http, manager, tokens["model_development"])
    outsider = Assistant(http, manager, workspace(http)["tokens"]["experiment_analysis"])

    older = http.post("/api/airport/batches", json={}, headers=analyst.headers).json()
    recorded = http.post(
        "/api/airport/batches", json={"record_replay": True}, headers=analyst.headers,
    ).json()
    run_id = recorded["id"]
    replay = f"/api/airport/batches/{run_id}/samples/1"
    assert http.get(replay, headers=analyst.headers).status_code == 200
    assert analyst.message({"message": "删除实验 2", "airport_run_id": run_id, "airport_sample_index": 1}).status_code == 202
    assert modeler.message({"message": "删除实验 2"}).status_code == 202
    assert outsider.message({"message": "删除实验 2"}).status_code == 202

    history = analyst.tool("list_airport_runs")
    assert [(entry["label"], entry["id"]) for entry in history] == [
        ("实验 2", run_id), ("实验 1", older["id"]),
    ]
    modeler.tool("delete_airport_run", status=403, run_id=run_id)
    outsider.tool("delete_airport_run", status=404, run_id=run_id)
    analyst.tool("delete_airport_run", status=422)
    assert analyst.tool("delete_airport_run", run_id=run_id) == {"id": run_id, "deleted": True}
    assert analyst.session.current_task().selected_run is None
    assert analyst.session.current_task().selected_sample is None
    assert [event["data"] for event in analyst.session.events if event["type"] == "airport_run_deleted"] == [{"id": run_id}]
    analyst.tool("delete_airport_run", status=404, run_id=run_id)

    with TestClient(create_app(settings=settings)) as reopened:
        assert reopened.get(replay, headers=analyst.headers).status_code == 404
        runs = reopened.get("/api/airport/batches", headers=analyst.headers).json()
        assert [run["id"] for run in runs] == [older["id"]]


def test_conversation_commands_keep_pi_contexts_distinct_and_archive_read_only(setup):
    http, manager, settings, tokens = setup
    analyst = Assistant(http, manager, tokens["experiment_analysis"])
    initial = analyst.pi.conversation_id
    base = "/api/agent/airport-conversations"
    active = "/api/agent/airport-conversation"
    headers = analyst.headers
    assert analyst.message({"message": "第一条实验讨论"}).status_code == 202
    assert http.post(base, headers=headers).status_code == 409
    assert http.post(f"{base}/{initial}/archive", headers=headers).status_code == 409
    analyst.settle("第一条实验回复")

    created = http.post(base, headers=headers)
    assert created.status_code == 201, created.text
    assert created.json()["messages"] == [] and created.json()["session_id"] is None
    second = created.json()["conversation"]["id"]
    assert initial != second
    assert http.post("/api/agent/sessions", params={"conversation_id": initial}, headers=headers).status_code == 409

    new_analyst = Assistant(http, manager, tokens["experiment_analysis"])
    assert new_analyst.pi.conversation_id == second
    assert new_analyst.message({"message": "第二条实验讨论"}).status_code == 202
    new_analyst.settle("第二条实验回复")

    restored = http.post(f"{base}/{initial}/select", headers=headers).json()
    assert [message["text"] for message in restored["messages"]] == ["第一条实验讨论", "第一条实验回复"]
    resumed = Assistant(http, manager, tokens["experiment_analysis"])
    assert resumed.pi.conversation_id == initial and resumed.url != analyst.url

    archived = http.post(f"{base}/{initial}/archive", headers=headers).json()
    assert archived["conversation"]["id"] == second
    assert archived["messages"][0]["text"] == "第二条实验讨论"
    sessions = http.get(base, headers=headers).json()
    assert [(item["title"], bool(item["archived_at"])) for item in sessions] == [
        ("第二条实验讨论", False), ("第一条实验讨论", True),
    ]
    archive_view = http.post(f"{base}/{initial}/select", headers=headers).json()
    assert archive_view["conversation"]["archived_at"]
    assert archive_view["messages"] == restored["messages"]
    assert http.post("/api/agent/sessions", headers=headers).status_code == 409
    assert http.post(f"{base}/{initial}/select", headers=auth(tokens["model_development"])).status_code == 404
    other_workspace = auth(workspace(http)["tokens"]["experiment_analysis"])
    assert http.post(f"{base}/{initial}/select", headers=other_workspace).status_code == 404

    with TestClient(create_app(settings=settings)) as reopened:
        after_reload = reopened.get(active, headers=headers).json()
        assert after_reload["conversation"]["id"] == initial
        assert after_reload["messages"] == archive_view["messages"]
        model_conversations = reopened.get(base, headers=auth(tokens["model_development"])).json()
        assert len(model_conversations) == 1 and model_conversations[0]["title"] == "新对话"


def test_new_and_archive_generate_pi_compatible_conversation_ids(setup, monkeypatch):
    http, _, _, tokens = setup
    headers = auth(tokens["model_development"])
    monkeypatch.setattr("app.airport.store.token_urlsafe", lambda size: "old-unsafe-id-")
    ids = iter(["1a" * 18, "2b" * 18])
    monkeypatch.setattr("app.airport.store.token_hex", lambda size: next(ids))
    old = http.post("/api/agent/airport-conversations", headers=headers).json()["conversation"]
    assert old["id"] == "airport_" + "1a" * 18
    response = http.post(f"/api/agent/airport-conversations/{old['id']}/archive", headers=headers)
    assert response.status_code == 200, response.text
    active = response.json()["conversation"]
    assert active["id"] == "airport_" + "2b" * 18
    assert not active["archived_at"]
    assert response.json()["messages"] == []


def test_migrating_flat_history_preserves_messages_and_the_pi_conversation_id(tmp_path):
    settings = replace(get_settings(), data_dir=tmp_path, agent_session_dir=tmp_path / "pi")
    previous = create_app(settings=settings)
    with TestClient(previous) as http:
        token = workspace(http)["tokens"]["model_development"]
    workspace_id, role = previous.state.airport_store.lookup(token)
    with sqlite3.connect(previous.state.airport_store.path) as database:
        database.execute("DROP TABLE conversation")
        database.execute("DROP TABLE assistant_conversations")
        database.execute("""
            CREATE TABLE conversation (
                sequence INTEGER PRIMARY KEY, workspace_id TEXT NOT NULL,
                assistant_role TEXT NOT NULL, id TEXT NOT NULL, message_role TEXT NOT NULL, text TEXT NOT NULL,
                UNIQUE(workspace_id, assistant_role, id)
            )
        """)
        database.executemany("""
            INSERT INTO conversation (workspace_id, assistant_role, id, message_role, text) VALUES (?, ?, ?, ?, ?)
        """, [
            (workspace_id, role, "old-user", "user", "原来的问题"),
            (workspace_id, role, "old-reply", "assistant", "原来的回答"),
        ])

    manager = AgentSessionManager(settings, client_factory=FakePi)
    with TestClient(create_app(settings=settings, agent_manager=manager)) as http:
        restored = http.get("/api/agent/airport-conversation", headers=auth(token)).json()
        expected_pi_id = f"airport_{workspace_id}_{role}"
        assert restored["conversation"]["id"] == expected_pi_id
        assert restored["conversation"]["title"] == "原有对话"
        assert [message["text"] for message in restored["messages"]] == ["原来的问题", "原来的回答"]
        assert Assistant(http, manager, token).pi.conversation_id == expected_pi_id


def test_agent_workflow_roundtrip(setup):
    http, manager, _, tokens = setup
    agent = Assistant(http, manager, tokens["model_development"])
    assert agent.message({"message": "调整流程"}).status_code == 202
    initial = agent.tool("get_airport_model")
    flow = initial["model"]["workflow"]
    assert len(flow["roles"]) == 18 and len(flow["phases"]) == 4
    role = flow["roles"][0]
    role["activities"] = {"missing": ["记录"]}
    agent.tool("update_airport_model", revision=initial["revision"], changes={"workflow": flow}, status=422)
    role.update(responsibility="记录", activities={"P4": ["汇总", "归档"]})
    flow["roles"].reverse()
    agent.tool("update_airport_model", revision=initial["revision"], changes={"workflow": flow})
    assert agent.tool("get_airport_model")["model"]["workflow"] == flow


def test_edit_flow_is_atomic_and_scoped_to_project_and_snapshot(setup):
    http, manager, _, tokens = setup
    editor = Assistant(http, manager, tokens["model_development"])
    analyst = Assistant(http, manager, tokens["experiment_analysis"])
    assert editor.message({"message": "在 05 后插入复核"}).status_code == 202
    assert "workflow_changes" in editor.pi.prompt_text
    state = editor.tool("get_airport_model")
    assert state["workflow_contract"]["ports"]["support"]["next"] == "join"
    revision = state["revision"]
    patch = {
        "nodes": {"inspect": {"op": "step", "lane": "aircraft", "phase": "P2", "row": 2,
                              "name": "复核", "participants": {"R16": "复核单机状态"}, "minutes": 4}},
        "edges": {"e05-06": {"target": "inspect"}, "pass": {"source": "inspect", "target": "06"}},
    }
    editor.tool("update_airport_model", revision=revision, workflow_changes={"nodes": patch["nodes"]}, status=422)
    editor.tool("update_airport_model", revision=revision, workflow_changes={"roles": {"R16": None}}, status=422)
    assert editor.tool("get_airport_model")["revision"] == revision
    applied = editor.tool("update_airport_model", revision=revision, workflow_changes=patch)
    editor.tool("update_airport_model", revision=revision, workflow_changes=patch, status=409)
    assert analyst.message({"message": "运行记录回放"}).status_code == 202
    analyst.tool("update_airport_model", revision=applied["revision"], workflow_changes=patch, status=403)
    analyst.tool("configure_airport_experiment", changes={"record_replay": True})
    run = analyst.tool("run_airport_simulation")
    sample = analyst.tool("get_airport_results", sample_index=1, event_limit=100)
    assert sample["replay"]["tasks"]["PATROL"] == "expired"
    assert any(e["node_id"] == "inspect" for e in sample["replay"]["events"])
    assert http.post("/api/airport/workspaces/copy", headers=analyst.headers).status_code == 403
    copied = http.post("/api/airport/workspaces/copy", headers=editor.headers).json()["tokens"]
    copy_headers = auth(copied["experiment_analysis"])
    assert http.get("/api/airport/batches", headers=copy_headers).json() == []
    assert http.get(f"/api/airport/batches/{run['id']}", headers=copy_headers).status_code == 404
    assert http.get("/api/agent/airport-conversation", headers=auth(copied["model_development"])).json()["messages"] == []
    undo = {"nodes": {"inspect": None}, "edges": {"e05-06": {"target": "06"}, "pass": None}}
    saved = editor.tool("update_airport_model", revision=applied["revision"], workflow_changes=undo)
    assert saved["model"] == state["model"]
    assert analyst.tool("get_airport_results", run_id=run["id"])["model"]["workflow"] == applied["model"]["workflow"]
    assert http.get("/api/airport/workspaces/current", headers=copy_headers).json()["scenario"]["workflow"] == applied["model"]["workflow"]
    basic = http.post("/api/airport/workspaces?template=basic").json()["scenario"]["workflow"]
    assert len(basic["nodes"]) == 12 and not basic["roles"]


def test_agent_edits_role_and_individual_duties_without_replacing_neighbors(setup):
    http, manager, _, tokens = setup
    editor = Assistant(http, manager, tokens["model_development"])
    assert editor.message({"message": "调整岗位和小阶段分工并保存", "airport_phases_on_top": False}).status_code == 202
    assert "顶部每列一个岗位" in editor.pi.prompt_text
    assert "泳道图工具栏的「行列对调」" in editor.pi.prompt_text
    assert "duty_changes" in editor.pi.prompt_text
    state = editor.tool("get_airport_model")
    assert "duty_changes" in state["workflow_contract"]["duties"]
    old = state["model"]["workflow"]
    patch = {"roles": {"R08": {"name": "起飞线联络员", "responsibility": "汇集单机信息"},
                       "R19": {"name": "记录员"}}}
    result = editor.tool("update_airport_model", revision=state["revision"], workflow_changes=patch,
                         duty_changes={"05": {"R08": "报告就绪状态", "R10": None, "R19": "登记结果"},
                                       "14": {"R19": "登记完成状态"}})
    saved = http.get("/api/airport/workspaces/current", headers=editor.headers).json()["scenario"]["workflow"]
    assert saved == result["model"]["workflow"]
    assert saved["roles"][7] == {**old["roles"][7], **patch["roles"]["R08"]}
    assert saved["roles"][-1]["id"] == "R19"
    duties = {node["id"]: node["participants"] for node in saved["nodes"]}
    assert duties["05"] == {"R08": "报告就绪状态", "R16": old["nodes"][4]["participants"]["R16"], "R19": "登记结果"}
    assert duties["14"] == {**old["nodes"][-1]["participants"], "R19": "登记完成状态"}
    assert saved["nodes"][:4] == old["nodes"][:4] and saved["edges"] == old["edges"]
    editor.tool("update_airport_model", revision=state["revision"], duty_changes={"05": {"R08": "过期"}}, status=409)
    for changes in ({"missing": {"R08": "复核"}}, {"05": {"missing": "复核"}}, {"05": {"R07": None}},
                    {"05": {"R08": " "}}, {"05": {}}, {"05": {"R08": 7}}):
        editor.tool("update_airport_model", revision=result["revision"], status=422,
                    workflow_changes={"roles": {"R08": {"name": "不得写入"}}}, duty_changes=changes)
    editor.tool("update_airport_model", revision=result["revision"], status=422,
                workflow_changes={"nodes": {"05": {"participants": {}}}}, duty_changes={"05": {"R08": "冲突"}})
    assert editor.tool("get_airport_model")["model"] == result["model"]
    updated = editor.tool("update_airport_model", revision=result["revision"], duty_changes={"05": {"R08": "复核"}})
    assert updated["model"]["workflow"]["nodes"][4]["participants"] == {**duties["05"], "R08": "复核"}
    removed = editor.tool("update_airport_model", revision=updated["revision"], workflow_changes={"roles": {"R19": None}},
                          duty_changes={"05": {"R19": None}, "14": {"R19": None}})
    assert len(removed["model"]["workflow"]["roles"]) == 18
    assert all("R19" not in node["participants"] for node in removed["model"]["workflow"]["nodes"])


def test_stage_draft_and_agent_share_edits_without_writing_during_preview(setup):
    http, manager, _, tokens = setup
    editor = Assistant(http, manager, tokens["model_development"])
    analyst = Assistant(http, manager, tokens["experiment_analysis"])
    assert editor.message({"message": "调整顺序", "airport_phases_on_top": "false"}).status_code == 422
    assert editor.message({"message": "添加阶段和小阶段，调整次序并应用"}).status_code == 202
    assert "顶部按阶段分组，每列一个小阶段，左侧每行一个岗位" in editor.pi.prompt_text
    assert "只改变视图，无需修改模型" in editor.pi.prompt_text
    assert "stage_edits" in editor.pi.prompt_text
    baseline = editor.tool("get_airport_model")
    assert "move_step" in baseline["workflow_contract"]["stages"]
    flow = baseline["model"]["workflow"]
    actions = [
        {"action": "add_phase", "id": "P5", "name": "交接", "position": 3},
        {"action": "add_step", "id": "15", "name": "汇总", "phase": "P2", "position": 3, "edge_id": "e05-06"},
        {"action": "rename_phase", "id": "P5", "name": "作业复核"},
        {"action": "rename_step", "id": "15", "name": "单机复核"},
        {"action": "move_phase", "id": "P5", "position": 2},
        {"action": "move_step", "id": "15", "phase": "P5", "position": 1},
    ]
    path = "/api/airport/model/stages/preview"
    body = {"workflow": flow, "stage_edits": actions}
    assert http.post(path, headers=analyst.headers, json=body).status_code == 403
    preview = http.post(path, headers=editor.headers, json=body)
    assert preview.status_code == 200, preview.text
    assert editor.tool("get_airport_model")["revision"] == baseline["revision"]
    assert [p["id"] for p in preview.json()["phases"]] == ["P1", "P5", "P2", "P3", "P4"]
    for bad in ({"action": "delete_phase", "id": "P5"}, {"action": "delete_step", "id": "06"},
                {"action": "move_phase", "id": "P2", "position": 8}, {"action": "other", "id": "P1"}):
        assert http.post(path, headers=editor.headers, json={**body, "stage_edits": actions + [bad]}).status_code == 422
        editor.tool("update_airport_model", revision=baseline["revision"], stage_edits=actions + [bad], status=422)
    editor.tool("update_airport_model", revision=baseline["revision"], stage_edits=actions,
                changes={"workflow": flow}, status=422)
    assert editor.tool("get_airport_model")["model"] == baseline["model"]
    applied = editor.tool("update_airport_model", revision=baseline["revision"], stage_edits=actions,
                          duty_changes={"15": {"R16": "核对记录"}})
    expected = preview.json()
    next(n for n in expected["nodes"] if n["id"] == "15")["participants"]["R16"] = "核对记录"
    assert applied["model"]["workflow"] == expected
    editor.tool("update_airport_model", revision=baseline["revision"], stage_edits=actions, status=409)
    assert analyst.message({"message": "检查阶段"}).status_code == 202
    removals = [{"action": "delete_step", "id": "15"}, {"action": "delete_phase", "id": "P5"}]
    analyst.tool("update_airport_model", revision=applied["revision"], stage_edits=removals, status=403)
    saved = editor.tool("update_airport_model", revision=applied["revision"], stage_edits=removals)
    assert saved["model"]["workflow"]["edges"] == flow["edges"]
    assert saved["model"]["workflow"]["phases"] == flow["phases"]
    assert len(saved["model"]["workflow"]["nodes"]) == 14


def test_agent_places_a_block_without_changing_duties_or_execution(setup):
    http, manager, _, tokens = setup
    editor = Assistant(http, manager, tokens["model_development"])
    assert editor.message({"message": "只把 02 流程块移到调度员格"}).status_code == 202
    assert "block_role" in editor.pi.prompt_text
    prior = editor.tool("get_airport_model")
    assert "block_role" in prior["workflow_contract"]["duties"]
    nodes = prior["model"]["workflow"]["nodes"]
    assert nodes[1]["block_role"] == "R03"
    editor.tool("update_airport_model", revision=prior["revision"], status=422,
                workflow_changes={"nodes": {"02": {"block_role": "unknown"}}})
    moved = editor.tool("update_airport_model", revision=prior["revision"],
                        workflow_changes={"nodes": {"02": {"block_role": "R06"}}})
    nodes[1]["block_role"] = "R06"
    assert moved["model"] == prior["model"]
    assert http.get("/api/airport/workspaces/current", headers=editor.headers).json()["scenario"]["workflow"]["nodes"] == nodes
    reset = editor.tool("update_airport_model", revision=moved["revision"],
                        workflow_changes={"nodes": {"02": {"block_role": None}}})
    nodes[1]["block_role"] = None
    assert reset["model"] == prior["model"]
    removed = editor.tool("update_airport_model", revision=reset["revision"],
                          workflow_changes={"roles": {"R07": None}}, duty_changes={"03": {"R07": None}, "12": {"R07": None}})
    assert all(n["block_role"] != "R07" for n in removed["model"]["workflow"]["nodes"])

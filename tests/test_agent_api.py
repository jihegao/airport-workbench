from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.agent.session import AgentSessionManager
from app.config import get_settings
from app.main import create_app


class FakePi:
    def __init__(self, *, tool_session_id, tool_token, on_event, **_):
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

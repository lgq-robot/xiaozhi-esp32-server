"""华为 AI 音箱与华为查找设备的受控 Home Assistant 工具测试。"""

from types import SimpleNamespace

import pytest

from plugins_func.functions.huawei_home_assistant import (
    control_huawei_speaker,
    find_huawei_device,
)
from plugins_func.register import Action


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeAsyncClient:
    calls = []
    get_calls = []
    status_code = 200
    get_status_code = 200
    states = []

    def __init__(self, *args, **kwargs):
        self.timeout = kwargs.get("timeout")

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        self.__class__.calls.append(
            {"url": url, "headers": headers or {}, "json": json or {}}
        )
        return FakeResponse(self.__class__.status_code)

    async def get(self, url, headers=None):
        self.__class__.get_calls.append({"url": url, "headers": headers or {}})
        return FakeResponse(self.__class__.get_status_code, self.__class__.states)


@pytest.fixture
def fake_httpx(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.get_calls = []
    FakeAsyncClient.status_code = 200
    FakeAsyncClient.get_status_code = 200
    FakeAsyncClient.states = [
        {
            "entity_id": "button.pura_80_ultra_ring_device",
            "attributes": {"friendly_name": "P80 响铃"},
        },
        {
            "entity_id": "button.pura70_ring_device",
            "attributes": {"friendly_name": "P70 响铃"},
        },
        {
            "entity_id": "button.187_39de_p60_ring_device",
            "attributes": {"friendly_name": "P60 响铃"},
        },
        {
            "entity_id": "button.xiao_qi_de_matepad_pro_ring_device",
            "attributes": {"friendly_name": "Pad 响铃"},
        },
    ]
    monkeypatch.setattr(
        "plugins_func.functions.huawei_home_assistant.httpx.AsyncClient",
        FakeAsyncClient,
    )
    return FakeAsyncClient


def _conn(default_device=None):
    return SimpleNamespace(
        config={
            "plugins": {
                "home_assistant": {
                    "base_url": "http://192.168.3.35:8123/",
                    "api_key": "test-token",
                    "huawei_speaker": {
                        "name": "客厅华为 AI 音箱 2e",
                        "entity_id": "media_player.ke_ting_aiyin_xiang_2e_speaker",
                        "device_id": "speaker-device-id",
                    },
                    "huawei_devices": {
                        "p80": {
                            "name": "P80",
                            "ring_entity_id": "button.pura_80_ultra_ring_device",
                            "aliases": ["Pura 80 Ultra", "Pura 80"],
                        },
                        "p70": {
                            "name": "P70",
                            "ring_entity_id": "button.pura70_ring_device",
                            "aliases": ["Pura70", "Pura 70"],
                        },
                        "p60": {
                            "name": "P60",
                            "ring_entity_id": "button.187_39de_p60_ring_device",
                            "aliases": ["187 P60"],
                        },
                        "pad": {
                            "name": "Pad",
                            "ring_entity_id": "button.xiao_qi_de_matepad_pro_ring_device",
                            "aliases": ["MatePad", "MatePad Pro", "平板"],
                        },
                    },
                    "default_huawei_device": default_device,
                }
            }
        }
    )


async def test_speaker_play_uses_allowlisted_media_player_service(fake_httpx):
    result = await control_huawei_speaker(_conn(), action="play")
    assert result.action == Action.RECORD
    assert fake_httpx.calls == [
        {
            "url": "http://192.168.3.35:8123/api/services/media_player/media_play",
            "headers": {
                "Authorization": "Bearer test-token",
                "Content-Type": "application/json",
            },
            "json": {"entity_id": "media_player.ke_ting_aiyin_xiang_2e_speaker"},
        }
    ]


@pytest.mark.parametrize(
    ("action", "response_action", "verb"),
    [
        ("pause", Action.RESPONSE, "暂停"),
        ("stop", Action.RESPONSE, "停止"),
    ],
)
async def test_speaker_pause_stop(fake_httpx, action, response_action, verb):
    result = await control_huawei_speaker(_conn(), action=action)
    assert result.action == response_action
    assert verb in result.response
    assert fake_httpx.calls[0]["url"].endswith(
        f"/api/services/media_player/media_{action}"
    )


async def test_speaker_voice_command_uses_huawei_speaker_action(fake_httpx):
    result = await control_huawei_speaker(
        _conn(), action="voice_command", text="播放一首儿歌", silent=False
    )
    assert result.action == Action.RECORD
    call = fake_httpx.calls[0]
    assert call["url"].endswith(
        "/api/services/huawei_smarthome/speaker_action"
    )
    assert call["json"] == {
        "device_id": "speaker-device-id",
        "action": "voice_command",
        "text": "播放一首儿歌",
        "silent": False,
    }


async def test_speaker_tts_rejects_empty_and_long_text(fake_httpx):
    empty = await control_huawei_speaker(_conn(), action="tts", text=" ")
    assert empty.action == Action.ERROR
    assert fake_httpx.calls == []

    long_text = await control_huawei_speaker(_conn(), action="tts", text="字" * 301)
    assert long_text.action == Action.ERROR
    assert fake_httpx.calls == []


async def test_find_device_by_name_and_alias(fake_httpx):
    first = await find_huawei_device(_conn(), device="P80手机")
    assert first.action == Action.RECORD
    assert fake_httpx.calls[-1]["url"].endswith("/api/services/button/press")
    assert fake_httpx.calls[-1]["json"] == {
        "entity_id": "button.pura_80_ultra_ring_device"
    }
    assert fake_httpx.get_calls[-1]["url"].endswith("/api/states")

    second = await find_huawei_device(_conn(), device="Pad")
    assert second.action == Action.RECORD
    assert fake_httpx.calls[-1]["json"] == {
        "entity_id": "button.xiao_qi_de_matepad_pro_ring_device"
    }


async def test_find_device_follows_current_ha_friendly_name(fake_httpx):
    fake_httpx.states[0]["attributes"]["friendly_name"] = "客厅主力机 响铃"
    result = await find_huawei_device(_conn(), device="客厅主力机")
    assert result.action == Action.RECORD
    assert fake_httpx.calls[-1]["json"] == {
        "entity_id": "button.pura_80_ultra_ring_device"
    }


async def test_find_device_uses_default_only_when_configured(fake_httpx):
    no_default = await find_huawei_device(_conn(), device="我的手机")
    assert no_default.action == Action.RESPONSE
    assert "P80" in no_default.response
    assert fake_httpx.calls == []

    with_default = await find_huawei_device(
        _conn(default_device="p70"), device="我的手机"
    )
    assert with_default.action == Action.RECORD
    assert fake_httpx.calls[-1]["json"] == {
        "entity_id": "button.pura70_ring_device"
    }


async def test_find_device_rejects_unknown_name(fake_httpx):
    result = await find_huawei_device(_conn(), device="陌生设备")
    assert result.action == Action.RESPONSE
    assert "可选" in result.response
    assert fake_httpx.calls == []


async def test_ha_auth_error_is_reported_without_leaking_token(fake_httpx):
    fake_httpx.status_code = 401
    result = await find_huawei_device(_conn(), device="P70")
    assert result.action == Action.ERROR
    assert "令牌无效" in result.result
    assert "test-token" not in result.result
    assert "test-token" not in result.response


async def test_ha_token_file_is_supported(fake_httpx, tmp_path):
    token_file = tmp_path / ".ha_token"
    token_file.write_text("file-token\n", encoding="utf-8")
    conn = _conn()
    ha_config = conn.config["plugins"]["home_assistant"]
    ha_config["api_key"] = ""
    ha_config["api_key_file"] = str(token_file)

    result = await control_huawei_speaker(conn, action="play")

    assert result.action == Action.RECORD
    assert fake_httpx.calls[0]["headers"]["Authorization"] == "Bearer file-token"

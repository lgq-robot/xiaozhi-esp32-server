"""受控的 Home Assistant 华为设备工具。

只允许操作配置中显式绑定的客厅华为 AI 音箱 2e 与华为查找设备按钮，
不把任意 entity_id 或 HA 服务暴露给大模型。
"""

import re
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from config.logger import setup_logging
from plugins_func.register import Action, ActionResponse, ToolType, register_function

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__
logger = setup_logging()

_GENERIC_PHONE_ALIASES = {
    "手机",
    "我的手机",
    "电话",
    "我的电话",
    "设备",
    "华为手机",
    "找设备",
}


control_huawei_speaker_desc = {
    "type": "function",
    "function": {
        "name": "control_huawei_speaker",
        "description": (
            "通过 Home Assistant 控制客厅的华为 AI 音箱 2e。用户明确要求用华为音箱或小艺"
            "播放、暂停、停止、播放指定歌曲/儿歌/电台，或者让音箱执行语音指令、播报文字时调用。"
            "普通对话不要调用；音箱正在播放时也不要让 Jarvis 自己重复播报确认语。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["play", "pause", "stop", "voice_command", "tts"],
                    "description": (
                        "play=继续播放，pause=暂停，stop=停止，voice_command=让小艺执行"
                        "一段自然语言指令，tts=让音箱朗读 text 中的文字"
                    ),
                },
                "text": {
                    "type": "string",
                    "description": (
                        "action 为 voice_command 时是交给小艺的完整指令，例如“播放一首儿歌”；"
                        "action 为 tts 时是要朗读的文字。其他 action 不需要填写。"
                    ),
                },
                "silent": {
                    "type": "boolean",
                    "description": (
                        "仅用于 voice_command，默认 true，表示执行指令时尽量不添加小艺回复；"
                        "只有用户希望小艺回答问题时才填 false。"
                    ),
                },
            },
            "required": ["action"],
        },
    },
}


find_huawei_device_desc = {
    "type": "function",
    "function": {
        "name": "find_huawei_device",
        "description": (
            "通过 Home Assistant 中已绑定的华为云“查找设备”按钮，让华为手机或平板响铃。"
            "用户说找手机、找设备、手机放哪了、让某部手机响铃时必须调用本工具；"
            "不要回答自己不能找手机，也不要猜 Home Assistant 的 entity_id。"
            "device 填用户提到的设备名或别名；用户只说“找手机”且未指明具体设备时留空，"
            "由服务器配置的默认设备决定；未配置默认设备时本工具会让 Jarvis 追问。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": (
                        "用户说出的华为设备名称或别名，例如 Pura 80 Ultra、Pura70、P60、"
                        "MatePad Pro；没有指定具体设备时留空。"
                    ),
                }
            },
        },
    },
}


def _normalize_alias(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


def _get_plugin_config(conn: "ConnectionHandler") -> dict[str, Any]:
    plugins = conn.config.get("plugins", {})
    for key in ("home_assistant", "hass_state"):
        config = plugins.get(key)
        if isinstance(config, dict) and config:
            return config
    return {}


def _get_http_config(conn: "ConnectionHandler") -> tuple[str, str]:
    config = _get_plugin_config(conn)
    base_url = str(config.get("base_url") or "").strip().rstrip("/")
    api_key = str(config.get("api_key") or "").strip()
    if not api_key or "你的" in api_key or (
        api_key.startswith("<") and api_key.endswith(">")
    ):
        api_key_file = str(config.get("api_key_file") or "").strip()
        if api_key_file:
            try:
                api_key = Path(api_key_file).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise ValueError("无法读取 Home Assistant 访问令牌文件") from exc
    if not base_url or not api_key:
        raise ValueError("Home Assistant 地址或访问令牌未配置")
    if not base_url.startswith(("http://", "https://")):
        raise ValueError("Home Assistant 地址必须是 http:// 或 https://")
    return base_url, api_key


async def _post_ha_service(
    base_url: str, api_key: str, domain: str, service: str, payload: dict[str, Any]
) -> None:
    url = f"{base_url}/api/services/{domain}/{service}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    timeout = httpx.Timeout(10.0, connect=3.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise RuntimeError("Home Assistant 请求超时") from exc
    except httpx.RequestError as exc:
        raise RuntimeError("无法连接 Home Assistant") from exc

    if response.status_code >= 400:
        if response.status_code in (401, 403):
            raise RuntimeError("Home Assistant 访问令牌无效或无权限")
        raise RuntimeError(f"Home Assistant 返回 HTTP {response.status_code}")


async def _get_ha_states(base_url: str, api_key: str) -> dict[str, dict[str, Any]]:
    url = f"{base_url}/api/states"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    timeout = httpx.Timeout(10.0, connect=3.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url, headers=headers)
    except httpx.TimeoutException as exc:
        raise RuntimeError("Home Assistant 请求超时") from exc
    except httpx.RequestError as exc:
        raise RuntimeError("无法连接 Home Assistant") from exc

    if response.status_code >= 400:
        if response.status_code in (401, 403):
            raise RuntimeError("Home Assistant 访问令牌无效或无权限")
        raise RuntimeError(f"Home Assistant 返回 HTTP {response.status_code}")

    payload = response.json()
    if not isinstance(payload, list):
        raise RuntimeError("Home Assistant 状态响应格式异常")
    return {
        str(item.get("entity_id")): item
        for item in payload
        if isinstance(item, dict) and item.get("entity_id")
    }


def _get_speaker_config(config: dict[str, Any]) -> tuple[str, str, str]:
    speaker = config.get("huawei_speaker")
    if not isinstance(speaker, dict):
        raise ValueError("未配置 huawei_speaker")
    entity_id = str(speaker.get("entity_id") or "").strip()
    device_id = str(speaker.get("device_id") or "").strip()
    name = str(speaker.get("name") or "客厅华为 AI 音箱 2e").strip()
    if not entity_id.startswith("media_player."):
        raise ValueError("huawei_speaker.entity_id 必须是 media_player 实体")
    if not device_id:
        raise ValueError("huawei_speaker.device_id 未配置")
    return name, entity_id, device_id


def _get_huawei_devices(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    devices = config.get("huawei_devices")
    if not isinstance(devices, dict):
        return {}
    valid_devices: dict[str, dict[str, Any]] = {}
    for key, item in devices.items():
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("ring_entity_id") or "").strip()
        if not entity_id.startswith("button."):
            continue
        name = str(item.get("name") or key).strip()
        aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
        valid_devices[str(key)] = {
            "key": str(key),
            "name": name,
            "ring_entity_id": entity_id,
            "aliases": [str(alias) for alias in aliases if str(alias).strip()],
        }
    return valid_devices


def _friendly_device_name(entity_state: dict[str, Any], fallback: str) -> str:
    attributes = entity_state.get("attributes")
    if not isinstance(attributes, dict):
        return fallback
    friendly_name = str(attributes.get("friendly_name") or "").strip()
    if not friendly_name:
        return fallback
    display_name = re.sub(
        r"\s*(?:响铃|铃声|ring(?:\s+device)?)\s*$",
        "",
        friendly_name,
        flags=re.IGNORECASE,
    ).strip()
    return display_name or friendly_name


def _build_runtime_huawei_devices(
    config: dict[str, Any], states: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    devices = _get_huawei_devices(config)
    for item in devices.values():
        state = states.get(item["ring_entity_id"], {})
        friendly_name = ""
        attributes = state.get("attributes")
        if isinstance(attributes, dict):
            friendly_name = str(attributes.get("friendly_name") or "").strip()
        item["friendly_name"] = friendly_name
        item["display_name"] = _friendly_device_name(state, item["name"])
    return devices


def _device_names_text(devices: dict[str, dict[str, Any]]) -> str:
    return "、".join(item["display_name"] for item in devices.values())


def _resolve_huawei_device(
    config: dict[str, Any],
    devices: dict[str, dict[str, Any]],
    requested_device: str,
) -> tuple[dict[str, Any] | None, str | None]:
    if not devices:
        return None, "Home Assistant 里还没有配置可响铃的华为设备"

    requested = _normalize_alias(requested_device)
    default_raw = config.get("default_huawei_device")
    default_key = str(default_raw or "").strip()

    if not requested or requested in {_normalize_alias(x) for x in _GENERIC_PHONE_ALIASES}:
        if default_key:
            requested = _normalize_alias(default_key)
        else:
            return (
                None,
                f"要查找哪部华为设备？可选：{_device_names_text(devices)}",
            )

    aliases_by_device: list[tuple[str, dict[str, Any]]] = []
    for item in devices.values():
        candidates = {
            _normalize_alias(item["key"]),
            _normalize_alias(item["name"]),
            _normalize_alias(item["display_name"]),
            _normalize_alias(item["friendly_name"]),
            _normalize_alias(item["ring_entity_id"]),
            *(_normalize_alias(alias) for alias in item["aliases"]),
        }
        for candidate in candidates:
            if candidate:
                aliases_by_device.append((candidate, item))

    exact_matches = [
        item for candidate, item in aliases_by_device if candidate == requested
    ]
    if exact_matches:
        return exact_matches[0], None

    partial_matches = {
        item["key"]: item
        for candidate, item in aliases_by_device
        if len(candidate) >= 3
        and len(requested) >= 3
        and (candidate in requested or requested in candidate)
    }
    if len(partial_matches) == 1:
        return next(iter(partial_matches.values())), None
    if len(partial_matches) > 1:
        names = "、".join(item["display_name"] for item in partial_matches.values())
        return None, f"匹配到多部设备：{names}。请说明要找哪一部。"

    return None, f"没有找到“{requested_device}”。可选：{_device_names_text(devices)}"


@register_function(
    "control_huawei_speaker", control_huawei_speaker_desc, ToolType.SYSTEM_CTL
)
async def control_huawei_speaker(
    conn: "ConnectionHandler",
    action: str = "",
    text: str = "",
    silent: bool = True,
) -> ActionResponse:
    try:
        config = _get_plugin_config(conn)
        base_url, api_key = _get_http_config(conn)
        speaker_name, entity_id, device_id = _get_speaker_config(config)
        action = str(action or "").strip()

        if action in {"play", "pause", "stop"}:
            service = {
                "play": "media_play",
                "pause": "media_pause",
                "stop": "media_stop",
            }[action]
            await _post_ha_service(
                base_url,
                api_key,
                "media_player",
                service,
                {"entity_id": entity_id},
            )
            if action in {"pause", "stop"}:
                verb = "暂停" if action == "pause" else "停止"
                message = f"好，{speaker_name}已{verb}播放。"
                logger.bind(tag=TAG).info(
                    f"huawei speaker action={action} entity={entity_id} status=ok"
                )
                return ActionResponse(
                    action=Action.RESPONSE, result=message, response=message
                )
            message = f"让{speaker_name}继续播放"
            logger.bind(tag=TAG).info(
                f"huawei speaker action={action} entity={entity_id} status=ok"
            )
            return ActionResponse(
                action=Action.RECORD, result=message, response=message
            )

        if action not in {"voice_command", "tts"}:
            return ActionResponse(
                action=Action.ERROR,
                result="不支持的音箱动作",
                response="不支持的音箱动作。",
            )

        command_text = str(text or "").strip()
        if not command_text:
            return ActionResponse(
                action=Action.ERROR,
                result="缺少音箱指令文本",
                response="要交给音箱的内容是空的。",
            )
        if len(command_text) > 300:
            return ActionResponse(
                action=Action.ERROR,
                result="音箱指令过长",
                response="这段内容太长了，请缩短到 300 字以内。",
            )

        payload: dict[str, Any] = {
            "device_id": device_id,
            "action": action,
            "text": command_text,
        }
        if action == "voice_command":
            payload["silent"] = bool(silent)

        await _post_ha_service(
            base_url,
            api_key,
            "huawei_smarthome",
            "speaker_action",
            payload,
        )
        if action == "tts":
            message = f"已让{speaker_name}播报文字"
        else:
            message = f"已让{speaker_name}执行语音指令"
        logger.bind(tag=TAG).info(
            f"huawei speaker action={action} device={device_id} status=ok"
        )
        return ActionResponse(
            action=Action.RECORD, result=message, response=message
        )
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"控制华为音箱失败: {exc}")
        return ActionResponse(
            action=Action.ERROR,
            result=str(exc),
            response="控制客厅华为音箱失败，请检查 Home Assistant。",
        )


@register_function("find_huawei_device", find_huawei_device_desc, ToolType.SYSTEM_CTL)
async def find_huawei_device(
    conn: "ConnectionHandler", device: str = ""
) -> ActionResponse:
    try:
        config = _get_plugin_config(conn)
        base_url, api_key = _get_http_config(conn)
        states = await _get_ha_states(base_url, api_key)
        devices = _build_runtime_huawei_devices(config, states)
        target, message = _resolve_huawei_device(config, devices, device)
        if target is None:
            return ActionResponse(
                action=Action.RESPONSE, result=message, response=message
            )

        await _post_ha_service(
            base_url,
            api_key,
            "button",
            "press",
            {"entity_id": target["ring_entity_id"]},
        )
        result = f"已通过 Home Assistant 触发{target['display_name']}响铃"
        logger.bind(tag=TAG).info(
            f"huawei find device={target['key']} "
            f"entity={target['ring_entity_id']} status=ok"
        )
        return ActionResponse(
            action=Action.RECORD, result=result, response=result
        )
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"查找华为设备失败: {exc}")
        return ActionResponse(
            action=Action.ERROR,
            result=str(exc),
            response="让华为设备响铃失败，请检查 Home Assistant。",
        )

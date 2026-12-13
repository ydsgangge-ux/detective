"""把角色发言合成成 24kHz 单声道 PCM16，供浏览器边收边播。

方案取自参考项目的快速语音链路：MiMo TTS 走 chat/completions 的 SSE，
delta.audio.data 是 base64 PCM，首包即可播放，不必等整句合成完。
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from typing import Iterator

from ..runtime.roles import effective_seat

SAMPLE_RATE = 24000
TTS_MODEL = "mimo-v2.5-tts"
VOICES = ["冰糖", "茉莉", "苏打", "白桦", "Mia", "Chloe", "Milo", "Dean"]

_STAGE_RE = re.compile(r"[（(【\[][^）)】\]\n]{0,30}[）)】\]]|\*[^*\n]{0,30}\*")
_VISIBLE_RE = re.compile(r"[0-9A-Za-z\u4e00-\u9fff]")


class TtsUnavailable(RuntimeError):
    """没有可用的语音通道时抛出，接口层转成 503。"""


def clean_for_speech(text: str) -> str:
    """去掉（笑）（停顿）这类动作描述和证据编号，只留要念出来的话。"""
    spoken = _STAGE_RE.sub("", text or "")
    spoken = re.sub(r"\bev_[0-9a-f]{6,}\b", "", spoken)
    spoken = re.sub(r"[ \t]+", " ", spoken).strip()
    return spoken if _VISIBLE_RE.search(spoken) else ""


def voice_for_role(role_id: str) -> str:
    """按角色 id 稳定分配音色，保证同一角色每次声音一致。"""
    digest = sum(ord(char) for char in role_id)
    return VOICES[digest % len(VOICES)]


def _seat() -> dict:
    seat = effective_seat("seat_strong_a")
    if not seat.get("api_key"):
        raise TtsUnavailable("tts_api_key_missing")
    return seat


def stream_pcm(text: str, voice: str | None = None, style: str | None = None) -> Iterator[bytes]:
    """流式产出 PCM16LE 字节块；调用方需处理生成器内部的网络异常。"""
    spoken = clean_for_speech(text)
    if not spoken:
        return
    seat = _seat()
    payload = {
        "model": TTS_MODEL,
        "messages": [
            {"role": "user", "content": style or "用冷静、专业的语气朗读"},
            {"role": "assistant", "content": spoken[:1200]},
        ],
        "audio": {"format": "pcm16", "voice": voice if voice in VOICES else VOICES[0]},
        "stream": True,
    }
    request = urllib.request.Request(
        f"{str(seat['base_url']).rstrip('/')}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {seat['api_key']}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            for raw in response:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                if not data_str:
                    continue
                try:
                    data = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                for choice in data.get("choices") or []:
                    for node in (choice.get("delta"), choice.get("message")):
                        if not isinstance(node, dict):
                            continue
                        audio = node.get("audio")
                        if not isinstance(audio, dict):
                            continue
                        chunk = audio.get("data") or ""
                        if chunk:
                            pcm = base64.b64decode(chunk)
                            if pcm:
                                yield pcm
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "ignore")[:200]
        except Exception:
            pass
        raise TtsUnavailable(f"tts_http_{exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise TtsUnavailable(f"tts_network_error: {exc.reason}") from exc

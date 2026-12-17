"""OpenAI Realtime GA adapter for the Jarvis Live session contract."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import json
from typing import Any
from urllib.parse import urlencode, urlparse

import numpy as np

from core.openai_compat import jarvis_decls_to_openai_realtime_tools, map_voice_to_openai
from memory import config_manager as cfg

OPENAI_REALTIME_MODELS = (cfg.OPENAI_REALTIME_DEFAULT, "gpt-realtime-2.1")


# ── Event Shims Matching `google.genai` LiveServerMessage ───────────────────


class _LiveText:
    __slots__ = ("text",)

    def __init__(self, text: str):
        self.text = text


class _LivePart:
    __slots__ = ("text", "thought")

    def __init__(self, text: str):
        self.text = text
        self.thought = False


class _LiveModelTurn:
    __slots__ = ("parts",)

    def __init__(self, text: str):
        self.parts = [_LivePart(text)] if text else []


class _LiveServerContent:
    __slots__ = (
        "interrupted",
        "model_turn",
        "output_transcription",
        "input_transcription",
        "turn_complete",
    )

    def __init__(
        self,
        *,
        interrupted: bool = False,
        model_text: str = "",
        output_text: str = "",
        input_text: str = "",
        turn_complete: bool = False,
    ):
        self.interrupted = interrupted
        self.model_turn = _LiveModelTurn(model_text) if model_text else None
        self.output_transcription = _LiveText(output_text) if output_text else None
        self.input_transcription = _LiveText(input_text) if input_text else None
        self.turn_complete = turn_complete


class _LiveFuncCall:
    __slots__ = ("id", "name", "args")

    def __init__(self, call_id: str, name: str, args: dict[str, Any]):
        self.id = call_id
        self.name = name
        self.args = args


class _LiveToolCall:
    __slots__ = ("function_calls",)

    def __init__(self, function_calls: list[_LiveFuncCall]):
        self.function_calls = function_calls


class LiveCompatEvent:
    """Exact duck-type of `google.genai` LiveServerMessage consumed by `main.py`."""

    __slots__ = (
        "data",
        "server_content",
        "tool_call",
        "session_resumption_update",
        "go_away",
        "notice",
    )

    def __init__(
        self,
        *,
        data: bytes | None = None,
        server_content: _LiveServerContent | None = None,
        tool_call: _LiveToolCall | None = None,
        notice: str = "",
    ):
        self.data = data
        self.server_content = server_content
        self.tool_call = tool_call
        self.session_resumption_update = None
        self.go_away = None
        self.notice = notice


# ── Fast Vectorized 16 kHz -> 24 kHz PCM16 Upsampler ────────────────────────


def upsample_pcm16_16k_to_24k(pcm16_16k: bytes) -> bytes:
    """Convert 16 kHz 16-bit mono signed PCM to 24 kHz 16-bit mono signed PCM."""
    if not pcm16_16k:
        return b""
    if len(pcm16_16k) % 2 == 1:
        pcm16_16k = pcm16_16k[:-1]
    src = np.frombuffer(pcm16_16k, dtype="<i2")
    n_in = src.shape[0]
    if n_in == 0:
        return b""
    n_out = int(round(n_in * 1.5))
    x_old = np.linspace(0.0, 1.0, num=n_in, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
    dst = np.interp(x_new, x_old, src.astype(np.float32))
    return np.clip(dst, -32768, 32767).astype("<i2").tobytes()


# ── Extract System Prompt & Tool Declarations from LiveConnectConfig ────────


def extract_live_instructions_and_tools(
    live_config: Any,
    fallback_decls: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    sys_prompt = "You are JARVIS, a fast, capable, concise desktop AI assistant."
    decls: list[dict[str, Any]] = []

    if live_config is not None:
        si = getattr(live_config, "system_instruction", None)
        if isinstance(si, str) and si.strip():
            sys_prompt = si.strip()
        elif si is not None:
            parts = getattr(si, "parts", None) or (si.get("parts") if isinstance(si, dict) else None)
            if parts:
                txts = []
                for p in parts:
                    t = getattr(p, "text", None) or (p.get("text") if isinstance(p, dict) else None)
                    if t:
                        txts.append(str(t))
                if txts:
                    sys_prompt = "\n".join(txts).strip()

        raw_tools = getattr(live_config, "tools", None) or (
            live_config.get("tools") if isinstance(live_config, dict) else None
        )
        if raw_tools:
            for t in raw_tools:
                fds = getattr(t, "function_declarations", None) or (
                    t.get("function_declarations") if isinstance(t, dict) else None
                )
                if fds:
                    for fd in fds:
                        if isinstance(fd, dict):
                            decls.append(fd)
                        elif hasattr(fd, "model_dump"):
                            decls.append(fd.model_dump(exclude_none=True))

    if not decls and fallback_decls:
        decls = list(fallback_decls)
    return sys_prompt, decls


def _extract_turns_parts(turns: Any) -> list[dict[str, Any]]:
    """Normalize `send_client_content(turns=...)` into a flat list of part dicts."""
    if isinstance(turns, str):
        return [{"text": turns}]
    if isinstance(turns, dict):
        raw_parts = turns.get("parts") or []
        out = []
        for p in raw_parts:
            if isinstance(p, str):
                out.append({"text": p})
            elif isinstance(p, dict):
                out.append(p)
            elif getattr(p, "text", None):
                out.append({"text": str(p.text)})
        return out
    if isinstance(turns, (list, tuple)):
        out = []
        for t in turns:
            out.extend(_extract_turns_parts(t))
        return out
    return [{"text": str(turns)}]


# ── Tier 1: Native OpenAI Realtime WebSocket Session ────────────────────────


class OpenAIRealtimeSession:
    """Full-duplex WebSocket adapter for `wss://api.openai.com/v1/realtime`."""

    engine = "openai-realtime"

    def __init__(
        self,
        ws: Any,
        *,
        model: str,
        instructions: str,
        tool_decls: list[dict[str, Any]],
        voice: str = "",
        persona: str = "",
    ):
        self._ws = ws
        self.model = model
        self._instructions = instructions
        self._realtime_tools = jarvis_decls_to_openai_realtime_tools(tool_decls)
        self._voice = map_voice_to_openai(voice, persona, realtime=True)
        self._events: asyncio.Queue[LiveCompatEvent | BaseException | None] = asyncio.Queue()
        self._send_lock = asyncio.Lock()
        self._reader_task: asyncio.Task | None = None
        self._response_id: str | None = None
        self._pending_resp_task: asyncio.Task | None = None
        self._ready: asyncio.Future | None = None
        self._audio_item: tuple[str, int] | None = None
        self._audio_received = self._audio_written = 0
        self._ignore_response: str | None = None
        self._ignore_item: str | None = None
        self._closed = False

    async def start(self) -> None:
        audio_format = {"type": "audio/pcm", "rate": 24000}
        self._ready = asyncio.get_running_loop().create_future()
        self._reader_task = asyncio.create_task(self._ws_reader_loop())
        await self._ws_send({
            "type": "session.update",
            "session": {
                "type": "realtime",
                "output_modalities": ["audio"],
                "instructions": self._instructions,
                "audio": {
                    "input": {
                        "format": audio_format,
                        "transcription": {"model": "gpt-transcribe"},
                        "turn_detection": {
                            "type": "server_vad", "threshold": 0.55,
                            "prefix_padding_ms": 280, "silence_duration_ms": 520,
                            "create_response": True, "interrupt_response": True,
                        },
                    },
                    "output": {"format": audio_format, "voice": self._voice},
                },
                "tools": self._realtime_tools,
                "tool_choice": "auto",
            },
        })
        await asyncio.wait_for(self._ready, timeout=10.0)

    async def close(self) -> None:
        self._closed = True
        tasks = [t for t in (self._pending_resp_task, self._reader_task) if t and not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._ws.close()
        self._events.put_nowait(None)

    def note_playback(self, byte_count: int) -> None:
        """Accumulate PCM actually handed to the local output stream, not queued data."""
        if self._audio_item is not None:
            self._audio_written = min(self._audio_received, self._audio_written + byte_count)

    async def _ws_send(self, payload: dict[str, Any]) -> None:
        if self._closed:
            raise ConnectionError("OpenAI Realtime WebSocket is closed")
        raw = json.dumps(payload)
        async with self._send_lock:
            await self._ws.send(raw)

    async def send_realtime_input(self, audio: Any = None, **_kwargs: Any) -> None:
        if audio is None:
            return
        pcm16k = getattr(audio, "data", None)
        if pcm16k is None and isinstance(audio, dict):
            pcm16k = audio.get("data")
        if not pcm16k:
            return
        pcm24k = upsample_pcm16_16k_to_24k(bytes(pcm16k))
        if not pcm24k:
            return
        await self._ws_send(
            {
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm24k).decode("ascii"),
            }
        )

    async def send_client_content(self, turns: Any = None, turn_complete: bool = True) -> None:
        if self._pending_resp_task and not self._pending_resp_task.done():
            self._pending_resp_task.cancel()

        parts = _extract_turns_parts(turns)
        content: list[dict[str, str]] = []
        for part in parts:
            if part.get("text"):
                content.append({"type": "input_text", "text": str(part["text"])})
            elif isinstance(part.get("inline_data"), dict):
                image = part["inline_data"]
                mime, data = image.get("mime_type", "image/jpeg"), image.get("data")
                if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"} or not data:
                    continue
                b64 = base64.b64encode(bytes(data)).decode("ascii") if isinstance(data, (bytes, bytearray)) else str(data)
                content.append({"type": "input_image", "image_url": f"data:{mime};base64,{b64}"})
        if content:
            await self._ws_send({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user", "content": content,
            }})
        if turn_complete:
            await self._ws_send({"type": "response.create"})

    async def send_tool_response(self, function_responses: list[Any]) -> None:
        for fr in function_responses or ():
            call_id = str(getattr(fr, "id", "") or "")
            resp_obj = getattr(fr, "response", None) or {"result": "Done."}
            out_str = (
                resp_obj if isinstance(resp_obj, str) else json.dumps(resp_obj, ensure_ascii=False)
            )
            await self._ws_send(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": out_str[:28000],
                    },
                }
            )

        # Coalesce with `_flush_pending_vision()` if `screen_process` is about to
        # inject an image + `response.create` 5ms later.
        async def _deferred_create() -> None:
            await asyncio.sleep(0.03)
            if not self._closed:
                await self._ws_send({"type": "response.create"})

        if self._pending_resp_task and not self._pending_resp_task.done():
            self._pending_resp_task.cancel()
        self._pending_resp_task = asyncio.create_task(_deferred_create())

    async def cancel_response(self, *, server_cancelled: bool = False) -> None:
        if self._closed:
            return
        response_id, item = self._response_id, self._audio_item
        self._response_id, self._audio_item = None, None
        if response_id:
            self._ignore_response = response_id
        if item:
            self._ignore_item = item[0]
        if self._pending_resp_task and not self._pending_resp_task.done():
            self._pending_resp_task.cancel()
        if response_id and not server_cancelled:
            await self._ws_send({"type": "response.cancel", "response_id": response_id})
        if item and (response_id or self._audio_written < self._audio_received):
            await self._ws_send({"type": "conversation.item.truncate", "item_id": item[0],
                                 "content_index": item[1], "audio_end_ms": self._audio_written // 48})
        if response_id or item:
            self._emit(interrupted=True)

    def _emit(self, **kwargs) -> None:
        self._events.put_nowait(LiveCompatEvent(server_content=_LiveServerContent(**kwargs)))

    def _fail(self, exc: Exception) -> None:
        if self._ready is not None and not self._ready.done():
            self._ready.set_exception(exc)
        elif not self._closed:
            self._events.put_nowait(exc)

    async def _ws_reader_loop(self) -> None:
        try:
            async for raw in self._ws:
                ev = json.loads(raw)
                etype = ev.get("type")
                rid = ev.get("response_id") or (ev.get("response") or {}).get("id")
                if (rid and rid == self._ignore_response) or (
                    ev.get("item_id") and ev["item_id"] == self._ignore_item
                ):
                    continue
                if etype == "session.updated":
                    if self._ready is not None and not self._ready.done():
                        self._ready.set_result(None)
                elif etype == "response.created":
                    self._response_id = rid
                elif etype == "response.output_audio.delta" and ev.get("delta"):
                    item = (ev["item_id"], ev["content_index"])
                    if item != self._audio_item:
                        self._audio_item = item
                        self._audio_received = self._audio_written = 0
                    pcm = base64.b64decode(ev["delta"])
                    self._audio_received += len(pcm)
                    self._events.put_nowait(LiveCompatEvent(data=pcm))
                elif etype == "response.output_audio_transcript.delta" and ev.get("delta"):
                    self._emit(output_text=ev["delta"])
                elif etype == "response.output_text.delta" and ev.get("delta"):
                    self._emit(model_text=ev["delta"])
                elif etype == "conversation.item.input_audio_transcription.completed" and ev.get("transcript"):
                    self._emit(input_text=ev["transcript"].strip())
                elif etype == "conversation.item.input_audio_transcription.failed":
                    self._events.put_nowait(LiveCompatEvent(notice="OpenAI could not transcribe this turn."))
                elif etype == "input_audio_buffer.speech_started":
                    if self._response_id or (self._audio_item and self._audio_written < self._audio_received):
                        await self.cancel_response(server_cancelled=True)
                elif etype == "response.done":
                    if self._response_id == rid:
                        self._response_id = None
                    result = ev.get("response") or {}
                    status = result.get("status")
                    if status == "failed":
                        code = ((result.get("status_details") or {}).get("error") or {}).get("code")
                        self._fail(RuntimeError(f"OpenAI Realtime response failed ({_error_code(code)})."))
                        return
                    if status != "completed":
                        self._emit(interrupted=True)
                        continue
                    calls = []
                    allowed = {tool["name"] for tool in self._realtime_tools}
                    for item in result.get("output") or []:
                        if item.get("type") != "function_call":
                            continue
                        cid, name = item.get("call_id"), item.get("name")
                        try:
                            args = json.loads(item.get("arguments") or "{}")
                        except (ValueError, TypeError):
                            args = None
                        if name in allowed and cid and isinstance(args, dict):
                            calls.append(_LiveFuncCall(cid, name, args))
                        elif cid:
                            await self._ws_send({"type": "conversation.item.create", "item": {
                                "type": "function_call_output", "call_id": cid,
                                "output": "Tool call rejected: undeclared tool or invalid arguments.",
                            }})
                    if calls:
                        self._events.put_nowait(LiveCompatEvent(tool_call=_LiveToolCall(calls)))
                    else:
                        self._emit(turn_complete=True)
                elif etype == "error":
                    code = _error_code((ev.get("error") or {}).get("code"))
                    if code == "response_cancel_not_active":
                        continue
                    if code in {"invalid_api_key", "unauthorized"}:
                        self._fail(RuntimeError("Invalid API key for OpenAI Realtime."))
                    else:
                        self._fail(RuntimeError(f"OpenAI Realtime rejected an event ({code})."))
                    return
            self._fail(ConnectionError("OpenAI Realtime WebSocket closed by server"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail(exc)

    async def receive(self):
        while not self._closed:
            item = await self._events.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item


def _error_code(code: Any) -> str:
    # Do not expose remote error messages, which can include credentials or data.
    return code if isinstance(code, str) and len(code) < 80 and code.replace("_", "").isalnum() else "unknown"


@asynccontextmanager
async def connect_openai_live(*, api_key: str, live_config: Any,
                              fallback_decls=None, voice="", persona=""):
    """OpenAI Realtime GA, with a verified, same-provider local-speech fallback."""
    config = cfg.get_openai_cfg()
    key = (api_key or config["api_key"]).strip()
    if not key:
        raise RuntimeError("Invalid API key: no OpenAI key configured.")
    base_url = config["base_url"]
    instructions, tools = extract_live_instructions_and_tools(live_config, fallback_decls)
    origin = urlparse(base_url)
    if origin.scheme == "https" and origin.netloc.lower() == "api.openai.com" and origin.path.rstrip("/") == "/v1":
        import websockets

        models = dict.fromkeys((config["realtime_model"], *OPENAI_REALTIME_MODELS))
        headers = {"Authorization": f"Bearer {key}"}
        for model in models:
            if not model:
                continue
            url = "wss://api.openai.com/v1/realtime?" + urlencode({"model": model})
            opts = {"max_size": 16 * 1024 * 1024, "ping_interval": 20, "ping_timeout": 20, "open_timeout": 12}
            session = None
            try:
                try:
                    ws = await websockets.connect(url, additional_headers=headers, **opts)
                except TypeError:
                    ws = await websockets.connect(url, extra_headers=headers, **opts)
                session = OpenAIRealtimeSession(ws, model=model, instructions=instructions,
                                               tool_decls=tools, voice=voice, persona=persona)
                await session.start()
            except BaseException as exc:
                if session is not None:
                    await session.close()
                if not isinstance(exc, Exception):
                    raise
                status = getattr(getattr(exc, "response", None), "status_code", None) or getattr(exc, "status_code", None)
                if status == 401 or "invalid api key" in str(exc).lower():
                    raise RuntimeError("Invalid API key for OpenAI Realtime.") from None
                continue
            try:
                yield session
            finally:
                await session.close()
            return

    from core.local_speech_live import connect_local_speech_live

    async with connect_local_speech_live(provider="openai", api_key=key, model=config["model"],
                                         live_config=live_config, base_url=base_url,
                                         fallback_decls=fallback_decls) as fallback:
        yield fallback

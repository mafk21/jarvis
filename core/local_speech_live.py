"""Jarvis Live protocol over local speech and an explicitly chosen text API."""
from __future__ import annotations

import asyncio
import base64
from collections import deque
from contextlib import asynccontextmanager
import json
from urllib.parse import quote

import httpx
import numpy as np

from core.live_local_speech import LocalSpeech
from core.openai_compat import jarvis_decls_to_openai_chat_tools
from core.openai_live import (
    LiveCompatEvent, _LiveFuncCall, _LiveServerContent, _LiveToolCall,
    _extract_turns_parts, extract_live_instructions_and_tools,
)
from memory import config_manager as cfg


class LocalSpeechLiveSession:
    """One mic turn at a time with bounded, complete conversation history."""

    def __init__(self, *, provider, client, api_key, model, instructions, tool_decls,
                 base_url="", speech=None):
        if provider not in {"anthropic", "openai"}:
            raise ValueError("Unsupported local speech provider")
        self.engine = f"{provider}-local-speech"
        self.model = model
        self._claude = provider == "anthropic"
        self._client = client
        self._url = "https://api.anthropic.com/v1" if self._claude else base_url.rstrip("/")
        self._headers = ({"x-api-key": api_key, "anthropic-version": "2023-06-01"}
                         if self._claude else {"Authorization": f"Bearer {api_key}"})
        self._instructions = instructions
        chat_tools = jarvis_decls_to_openai_chat_tools(tool_decls)
        self._tools = ([{"name": f["name"], "description": f["description"],
                         "input_schema": f["parameters"]} for f in (t["function"] for t in chat_tools)]
                       if self._claude else chat_tools)
        self._allowed_tools = {t["function"]["name"] for t in chat_tools}
        self._speech = speech if speech is not None else LocalSpeech()
        self._events = asyncio.Queue()
        self._turn = None
        self._waiters = {}
        self._history = deque(maxlen=12)  # whole turns, never orphan tool results
        self._pending_history = None
        self._pending_bytes = 0
        self._notes = deque(maxlen=8)
        self._vision = asyncio.Queue(maxsize=1)
        self._preroll = deque(maxlen=5)
        self._pcm = bytearray()
        self._voiced = self._silence = 0
        self._recording = False
        self._closed = False

    def _check(self, response):
        label = "Claude" if self._claude else "OpenAI"
        if response.status_code == 401:
            raise RuntimeError(f"Invalid API key for {label} voice.")
        if not 200 <= response.status_code < 300:
            # No raw remote error bodies (may echo credentials or request data).
            raise RuntimeError(f"{label} voice API returned HTTP {response.status_code} for the configured model.")

    async def start(self):
        # The model lookup checks the key/endpoint/model without a generation.
        response = await self._client.get(f"{self._url}/models/{quote(self.model, safe='')}", headers=self._headers)
        self._check(response)
        await asyncio.to_thread(self._speech.prepare)

    async def close(self):
        self._closed = True
        await self.cancel_response()
        self._events.put_nowait(None)

    async def receive(self):
        while not self._closed:
            event = await self._events.get()
            if event is None:
                return
            if isinstance(event, Exception):
                raise event
            yield event

    def note_playback(self, byte_count):
        if self._pending_history is not None:
            self._pending_bytes -= byte_count
            if self._pending_bytes <= 0:
                self._history.append(self._pending_history)
                self._pending_history = None

    async def cancel_response(self):
        self._pending_history = None
        self._pending_bytes = 0
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
            await asyncio.gather(self._turn, return_exceptions=True)
        self._waiters.clear()
        if not self._vision.empty():
            self._vision.get_nowait()
        # Remove queued audio/text/tool events from the interrupted turn.
        while not self._events.empty():
            self._events.get_nowait()
        if not self._closed:
            self._events.put_nowait(LiveCompatEvent(server_content=_LiveServerContent(interrupted=True)))

    async def send_realtime_input(self, audio=None, **_kwargs):
        raw = audio.get("data") if isinstance(audio, dict) else getattr(audio, "data", None)
        if not raw or self._closed:
            return
        raw = bytes(raw[:len(raw) // 2 * 2])
        if not raw:
            return
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
        rms = float(np.sqrt(np.mean(samples * samples)))
        if not self._recording:
            self._preroll.append(raw)
            self._voiced = self._voiced + len(raw) if rms >= 0.018 else 0
            if self._voiced >= 3200:  # ~100ms
                if self._pending_history is not None or (self._turn is not None and not self._turn.done()):
                    await self.cancel_response()
                self._recording = True
                self._pcm.extend(b"".join(self._preroll))
                self._preroll.clear()
            return
        self._pcm.extend(raw)
        self._silence = self._silence + len(raw) if rms < 0.012 else 0
        if self._silence >= 19200 or len(self._pcm) >= 576000:  # 600ms / 18s
            pcm = bytes(self._pcm)
            self._pcm.clear()
            self._voiced = self._silence = 0
            self._recording = False
            self._turn = asyncio.create_task(self._run_turn(pcm=pcm))

    def _blocks(self, turns):
        blocks = []
        for part in _extract_turns_parts(turns):
            if part.get("text"):
                blocks.append({"type": "text", "text": str(part["text"])})
            elif isinstance(part.get("inline_data"), dict):
                image = part["inline_data"]
                mime, data = image.get("mime_type", "image/jpeg"), image.get("data")
                if mime not in {"image/jpeg", "image/png", "image/gif", "image/webp"} or not data:
                    continue
                b64 = base64.b64encode(bytes(data)).decode("ascii") if isinstance(data, (bytes, bytearray)) else str(data)
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
                              if self._claude else {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        return blocks

    async def send_client_content(self, turns=None, turn_complete=True):
        blocks = self._blocks(turns)
        if not blocks or self._closed:
            return
        if not turn_complete:
            self._notes.extend(b for b in blocks if b["type"] == "text")
            return
        if self._waiters and any(b["type"] in {"image", "image_url"} for b in blocks):
            # The guarded screen/camera tool sends its captured frame right after
            # posting the tool result to the same session. Keep them in one turn.
            if self._vision.empty():
                self._vision.put_nowait(blocks)
            return
        if self._pending_history is not None or (self._turn is not None and not self._turn.done()):
            await self.cancel_response()
        self._turn = asyncio.create_task(self._run_turn(blocks=blocks))

    async def send_tool_response(self, function_responses):
        for fr in function_responses:
            waiter = self._waiters.get(getattr(fr, "id", ""))
            if waiter and not waiter.done():
                result = getattr(fr, "response", None)
                waiter.set_result((result if isinstance(result, str) else json.dumps(result, ensure_ascii=False))[:28000])

    def _emit(self, **kwargs):
        self._events.put_nowait(LiveCompatEvent(server_content=_LiveServerContent(**kwargs)))

    async def _request(self, messages):
        payload = {"model": self.model, "messages": messages}
        if self._claude:
            payload.update(system=self._instructions, max_tokens=800)
            path = "messages"
        else:
            payload["messages"] = [{"role": "system", "content": self._instructions}, *messages]
            path = "chat/completions"
        if self._tools:
            payload["tools"] = self._tools
        response = await self._client.post(f"{self._url}/{path}", headers=self._headers, json=payload)
        self._check(response)
        return response.json()

    def _response(self, body):
        if self._claude:
            content = body.get("content") or []
            answer = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
            calls = [(b.get("id"), b.get("name"), b.get("input")) for b in content if b.get("type") == "tool_use"]
            return {"role": "assistant", "content": content}, answer, calls
        message = body["choices"][0]["message"]
        calls = [(c.get("id"), c["function"].get("name"), c["function"].get("arguments"))
                 for c in message.get("tool_calls") or []]
        return message, message.get("content") or "", calls

    async def _tool_results(self, calls):
        results, live = {}, []
        for cid, name, args in calls:
            if not isinstance(cid, str) or not cid or cid in results:
                raise RuntimeError("Voice API returned an invalid tool call ID.")
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                args = None
            if name not in self._allowed_tools or not isinstance(args, dict):
                results[cid] = "Tool call rejected: undeclared tool or invalid arguments."
                continue
            waiter = self._waiters[cid] = asyncio.get_running_loop().create_future()
            results[cid] = waiter
            live.append(_LiveFuncCall(cid, name, args))
        try:
            if live:
                self._events.put_nowait(LiveCompatEvent(tool_call=_LiveToolCall(live)))
            for cid, result in results.items():
                if isinstance(result, asyncio.Future):
                    results[cid] = await asyncio.wait_for(result, timeout=120)
            vision = []
            if any(call.name == "screen_process" for call in live):
                try:
                    vision = await asyncio.wait_for(self._vision.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    pass
            if self._claude:
                content = [{"type": "tool_result", "tool_use_id": cid, "content": result}
                           for cid, result in results.items()]
                return [{"role": "user", "content": content + vision}]
            messages = [{"role": "tool", "tool_call_id": cid, "content": result}
                        for cid, result in results.items()]
            if vision:
                messages.append({"role": "user", "content": vision})
            return messages
        finally:
            self._waiters.clear()

    async def _run_turn(self, blocks=None, pcm=None):
        try:
            if pcm is not None:
                transcript = await asyncio.to_thread(self._speech.transcribe, pcm)
                if not transcript:
                    self._emit(turn_complete=True)
                    return
                self._emit(input_text=transcript)
                blocks = [{"type": "text", "text": transcript}]
            turn = [{"role": "user", "content": [*self._notes, *blocks]}]
            self._notes.clear()
            history = [message for prior in self._history for message in prior]
            for _ in range(8):
                assistant, answer, calls = self._response(await self._request([*history, *turn]))
                turn.append(assistant)
                if calls:
                    turn.extend(await self._tool_results(calls))
                    continue
                audio = b""
                if answer:
                    try:
                        audio = await asyncio.to_thread(self._speech.synthesize, answer)
                    except RuntimeError as exc:
                        # Still deliver the answer and make the missing voice clear.
                        self._events.put_nowait(LiveCompatEvent(notice=str(exc)))
                        audio = b""
                    self._emit(output_text=answer)
                if audio:
                    self._pending_history = turn
                    self._pending_bytes = len(audio)
                    self._events.put_nowait(LiveCompatEvent(data=audio))
                else:
                    self._history.append(turn)
                self._emit(turn_complete=True)
                return
            self._events.put_nowait(LiveCompatEvent(notice="Voice turn stopped at the tool-call limit."))
            self._emit(turn_complete=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._events.put_nowait(exc)


@asynccontextmanager
async def connect_local_speech_live(*, provider, api_key, model, live_config, base_url="", fallback_decls=None):
    if not api_key:
        raise RuntimeError(f"Invalid API key: no {provider} key configured.")
    instructions, decls = extract_live_instructions_and_tools(live_config, fallback_decls)
    async with httpx.AsyncClient(timeout=45.0, follow_redirects=False) as client:
        session = LocalSpeechLiveSession(provider=provider, client=client, api_key=api_key,
                                         model=model, instructions=instructions,
                                         tool_decls=decls, base_url=base_url)
        try:
            await session.start()
            yield session
        finally:
            await session.close()


def connect_anthropic_live(*, live_config):
    config = cfg.get_anthropic_cfg()
    return connect_local_speech_live(provider="anthropic", api_key=config["api_key"],
                                     model=config["model"], live_config=live_config)

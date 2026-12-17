from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from core import local_speech_live, openai_live
from core.local_speech_live import LocalSpeechLiveSession
from memory import config_manager as cfg


DECLS = [{"name": "test_readback", "description": "Read a test fixture", "parameters": {"type": "OBJECT"}}]


class FakeSpeech:
    def __init__(self):
        self.prepared = False
        self.transcribed = []
        self.spoken = []

    def prepare(self):
        self.prepared = True

    def transcribe(self, pcm):
        self.transcribed.append(pcm)
        return "مرحبا"

    def synthesize(self, text):
        self.spoken.append(text)
        return b"\x01\x00" * 240


async def _mic_turn(session):
    for chunk in [b"\x00\x10" * 1024] * 5 + [bytes(2048)] * 10:
        await session.send_realtime_input(audio={"data": chunk})


async def _next(events):
    return await asyncio.wait_for(anext(events), 2)


def test_initial_setup_cloud_selection_and_legacy_key_misclassification(monkeypatch):
    data = {"openai_api_key": "sk-ant-fake-onboarding-key", "provider": "openai"}
    monkeypatch.setattr(cfg, "load_api_keys", lambda: data)
    for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert [cfg.provider_for_api_key(value) for value in ("sk-ant-fake", "sk-proj-fake", "AIza-fake")] == [
        "anthropic", "openai", "gemini"]
    assert not cfg.get_openai_cfg()["api_key"]
    assert cfg.get_anthropic_cfg()["api_key"] == data["openai_api_key"]
    assert cfg.resolve_cloud_engine() == "anthropic"
    data.update(openai_api_key="sk-proj-fake-openai-key", gemini_api_key="AIza-fake-gemini-key",
                anthropic_api_key="sk-ant-fake-claude-key", provider="auto")
    assert cfg.resolve_cloud_engine() == "gemini"
    assert cfg.resolve_cloud_engine(skip_engine="gemini") == "openai"
    data["provider"] = "anthropic"
    assert cfg.resolve_cloud_engine(skip_engine="anthropic") == "anthropic"
    data["provider"] = "openai"
    assert cfg.resolve_cloud_engine(skip_engine="openai") == "openai"
    data["provider"] = "gemini"
    assert cfg.resolve_cloud_engine() == "gemini"
    assert cfg.resolve_cloud_engine(skip_engine="gemini") == "openai"


@pytest.mark.asyncio
async def test_claude_mic_tool_history_and_local_audio():
    speech = FakeSpeech()
    requests = []

    def handle(req):
        assert req.url.host == "api.anthropic.com"
        assert req.headers["x-api-key"] == "mock-key"
        assert "authorization" not in req.headers
        if req.method == "GET":
            assert req.url.path == "/v1/models/mock-claude"
            return httpx.Response(200, json={"id": "mock-claude"})
        assert req.url.path == "/v1/messages"
        payload = json.loads(req.content)
        assert payload["system"] == "Test system"
        assert payload["tools"][0]["input_schema"]["type"] == "object"
        requests.append(payload["messages"])
        if len(requests) == 1:
            assert payload["messages"] == [{"role": "user", "content": [{"type": "text", "text": "مرحبا"}]}]
            return httpx.Response(200, json={"content": [
                {"type": "tool_use", "id": "fixture", "name": "test_readback", "input": {}},
            ]})
        return httpx.Response(200, json={"content": [{"type": "text", "text": "أهلا"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        session = LocalSpeechLiveSession(provider="anthropic", client=client, api_key="mock-key",
            model="mock-claude", instructions="Test system", tool_decls=DECLS, speech=speech)
        try:
            await session.start()
            assert speech.prepared
            events = session.receive()
            await _mic_turn(session)
            assert (await _next(events)).server_content.input_transcription.text == "مرحبا"
            call = (await _next(events)).tool_call.function_calls[0]
            assert (call.id, call.name, call.args) == ("fixture", "test_readback", {})
            await session.send_tool_response([SimpleNamespace(id="fixture", response={"ok": True})])
            assert (await _next(events)).server_content.output_transcription.text == "أهلا"
            pcm = (await _next(events)).data
            assert pcm == b"\x01\x00" * 240
            session.note_playback(len(pcm))
            assert (await _next(events)).server_content.turn_complete
            await session.send_client_content("What did I just say?")
            assert (await _next(events)).server_content.output_transcription.text == "أهلا"
            assert requests[1][-1]["content"][0]["tool_use_id"] == "fixture"
            assert requests[2][:-2] == requests[1]
            assert requests[2][-1]["content"][0]["text"] == "What did I just say?"
        finally:
            await session.close()


@pytest.mark.asyncio
async def test_local_speech_barge_in_drops_pending_response_and_tool_context():
    incoming = asyncio.Event()
    second = []

    async def handle(req):
        if req.method == "GET":
            return httpx.Response(200)
        messages = json.loads(req.content)["messages"]
        if messages[-1]["content"][0]["text"] == "old turn":
            incoming.set()
            await asyncio.Future()
        second.extend(messages)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "new answer"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        session = LocalSpeechLiveSession(provider="anthropic", client=client, api_key="mock-key",
            model="mock-claude", instructions="Test system", tool_decls=[], speech=FakeSpeech())
        try:
            await session.start()
            events = session.receive()
            await session.send_client_content("old turn")
            await asyncio.wait_for(incoming.wait(), 2)
            await _mic_turn(session)
            assert (await _next(events)).server_content.interrupted
            assert (await _next(events)).server_content.input_transcription.text == "مرحبا"
            assert (await _next(events)).server_content.output_transcription.text == "new answer"
            assert len(second) == 1
        finally:
            await session.close()


class FakeWS:
    def __init__(self, reply):
        self.reply = reply
        self.sent = []
        self.incoming = asyncio.Queue()
        self.closed = False

    async def send(self, data):
        frame = json.loads(data)
        self.sent.append(frame)
        if frame["type"] == "session.update":
            self.incoming.put_nowait(json.dumps(self.reply))

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.incoming.get()

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_openai_ga_header_ready_native_image_and_reconnect(monkeypatch):
    import websockets
    sockets = []

    async def connect(url, **kwargs):
        assert url == "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini"
        assert kwargs.get("additional_headers") == {"Authorization": "Bearer mock-key"}
        ws = FakeWS({"type": "session.updated"})
        sockets.append(ws)
        return ws

    monkeypatch.setattr(websockets, "connect", connect)
    monkeypatch.setattr(cfg, "get_openai_cfg", lambda: {
        "api_key": "mock-key", "base_url": "https://api.openai.com/v1", "model": "mock-chat",
        "realtime_model": "gpt-realtime-2.1-mini"})
    for _ in range(2):
        async with openai_live.connect_openai_live(api_key="", live_config=None) as session:
            await session.send_client_content({"parts": [{"inline_data": {"mime_type": "image/png", "data": b"mock image"}}]})
            assert sockets[-1].sent[1]["item"]["content"][0]["type"] == "input_image"
            assert sockets[-1].sent[2] == {"type": "response.create"}
    assert len(sockets) == 2 and all(ws.closed for ws in sockets)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 401])
async def test_openai_rejected_ga_only_falls_back_after_speech_and_model_ready(monkeypatch, status):
    import websockets
    sockets = []
    requests = []
    speech = FakeSpeech()
    real_async_client = httpx.AsyncClient

    async def connect(url, **kwargs):
        ws = FakeWS({"type": "error", "error": {"code": "model_not_found"}})
        sockets.append(ws)
        return ws

    def handle(req):
        assert req.url.host == "api.openai.com"
        assert req.headers["authorization"] == "Bearer mock-key"
        requests.append((req.method, req.url.path))
        if req.method == "GET":
            return httpx.Response(status, json={"id": "mock-chat"})
        payload = json.loads(req.content)
        assert payload["messages"][-1]["content"] == [{"type": "text", "text": "مرحبا"}]
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "reply"}}]})

    monkeypatch.setattr(websockets, "connect", connect)
    monkeypatch.setattr(local_speech_live.httpx, "AsyncClient", lambda **kw: real_async_client(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(local_speech_live, "LocalSpeech", lambda: speech)
    monkeypatch.setattr(cfg, "get_openai_cfg", lambda: {
        "api_key": "mock-key", "base_url": "https://api.openai.com/v1", "model": "mock-chat",
        "realtime_model": "gpt-realtime-2.1-mini"})
    cm = openai_live.connect_openai_live(api_key="", live_config=None)
    if status == 401:
        with pytest.raises(RuntimeError, match="Invalid API key"):
            async with cm:
                pytest.fail("Fallback yielded with a rejected key")
        assert not speech.prepared
        assert requests == [("GET", "/v1/models/mock-chat")]
    else:
        async with cm as session:
            assert session.engine == "openai-local-speech"
            assert speech.prepared
            await _mic_turn(session)
            events = session.receive()
            assert (await _next(events)).server_content.input_transcription.text == "مرحبا"
            assert (await _next(events)).server_content.output_transcription.text == "reply"
            assert (await _next(events)).data
        assert requests == [("GET", "/v1/models/mock-chat"), ("POST", "/v1/chat/completions")]
    assert len(sockets) == 2 and all(ws.closed for ws in sockets)


@pytest.mark.asyncio
async def test_no_unheard_local_reply_in_follow_up_history():
    requests = []

    def handle(req):
        if req.method == "GET":
            return httpx.Response(200)
        requests.append(json.loads(req.content)["messages"])
        return httpx.Response(200, json={"content": [{"type": "text", "text": "reply"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        session = LocalSpeechLiveSession(provider="anthropic", client=client, api_key="mock-key",
            model="mock-claude", instructions="Test system", tool_decls=[], speech=FakeSpeech())
        try:
            await session.start()
            events = session.receive()
            await session.send_client_content("old turn")
            assert (await _next(events)).server_content.output_transcription.text == "reply"
            chunk = (await _next(events)).data
            session.note_playback(len(chunk) // 2)
            await session.cancel_response()
            assert (await _next(events)).server_content.interrupted
            await session.send_client_content("new turn")
            assert (await _next(events)).server_content.output_transcription.text == "reply"
            assert [len(r) for r in requests] == [1, 1]
        finally:
            await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["redirect", "no-speech"])
async def test_custom_openai_fallback_does_not_claim_ready_on_redirect_or_missing_speech(monkeypatch, outcome):
    import websockets

    async def unexpected_websocket(*args, **kwargs):
        pytest.fail("A custom base URL must not send this key to OpenAI Realtime")

    def handle(req):
        assert str(req.url) == "https://test.invalid/v1/models/mock-chat"
        if outcome == "redirect":
            return httpx.Response(307, headers={"location": "https://other.invalid/"})
        return httpx.Response(200)

    class BrokenSpeech(FakeSpeech):
        def prepare(self):
            raise RuntimeError("No on-device voice is installed")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(websockets, "connect", unexpected_websocket)
    monkeypatch.setattr(local_speech_live.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(local_speech_live, "LocalSpeech", BrokenSpeech)
    monkeypatch.setattr(cfg, "get_openai_cfg", lambda: {
        "api_key": "mock-key", "base_url": "https://test.invalid/v1", "model": "mock-chat",
        "realtime_model": "gpt-realtime-2.1-mini"})
    with pytest.raises(RuntimeError, match="HTTP 307" if outcome == "redirect" else "No on-device voice"):
        async with openai_live.connect_openai_live(api_key="", live_config=None):
            pytest.fail("Fallback yielded before endpoint and local speech were ready")

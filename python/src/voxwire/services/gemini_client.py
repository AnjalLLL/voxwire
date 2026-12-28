import asyncio
import contextlib
import logging
from collections import deque

from google import genai
from google.genai import types
from voxwire.core.config import settings

logger = logging.getLogger(__name__)

GEMINI_OUTPUT_RATE = 24000

# Gemini Live ignores context sent as an unfinished turn, and answers (or cuts itself off) when it is sent as a
# finished turn or live text. So the AI looks mid-call context up itself, with a tool that is answered here.
# Test wording changes against the live API: a broader prompt made the AI stop using the caller's own tools.
CONTEXT_TOOL = "voxwire_call_context"
CONTEXT_PROMPT = (
    f"\n\nBefore answering anything that depends on what the user has open, is looking at or is doing right now, "
    f"call {CONTEXT_TOOL} to get the latest facts, even if you called it before. Don't mention the tool."
)


class GeminiLiveClient:
    """Gemini Live: send 16kHz PCM in, get 24kHz PCM out. Gemini's server-side VAD handles turns and barge-in."""

    output_rate = GEMINI_OUTPUT_RATE

    def __init__(self, model=None, voice=None, language=None, tools=None, on_tool_call=None, on_transcript=None,
                 on_interrupt=None, api_key=None):
        self.client = genai.Client(api_key=api_key or settings.GEMINI_API_KEY, http_options={"api_version": "v1beta"})
        self.model = model or settings.GEMINI_MODEL
        self.voice = voice
        self.language = language
        self.tools = tools or []
        self.on_tool_call = on_tool_call
        self.on_transcript = on_transcript
        self.on_interrupt = on_interrupt
        self.session = None
        self._stack = contextlib.AsyncExitStack()
        self._response_queue: asyncio.Queue = asyncio.Queue()
        self._recv_task = None
        self._context: deque[str] = deque(maxlen=20)  # newest last; bounds what one lookup returns

    async def connect(self, system_prompt: str = "You are a helpful AI assistant on a voice call."):
        logger.info(f"Connecting to Gemini Live API with model {self.model}")
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=system_prompt + CONTEXT_PROMPT,
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
        )
        if self.voice or self.language:
            config.speech_config = types.SpeechConfig(
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice))
                if self.voice else None,
                language_code=self.language,
            )
        # declared on every call: tools can't be added once the session is open
        config.tools = [types.Tool(function_declarations=[
            types.FunctionDeclaration(
                name=CONTEXT_TOOL, description="The latest facts about this call, such as what the user has open.",
                parameters_json_schema={"type": "object", "properties": {}},
            ),
            *(types.FunctionDeclaration(
                name=t["name"], description=t["description"], parameters_json_schema=t["parameters"]
            ) for t in self.tools),
        ])]
        # live.connect() is an async context manager, not an awaitable
        self.session = await self._stack.enter_async_context(
            self.client.aio.live.connect(model=self.model, config=config)
        )
        self._recv_task = asyncio.create_task(self._receive_loop())
        logger.info("Connected to Gemini Live API")

    async def _receive_loop(self):
        try:
            while True:  # receive() ends after each turn, so loop forever
                async for message in self.session.receive():
                    await self._handle(message)
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.error(f"Error in Gemini receive loop: {e}")
        self._response_queue.put_nowait(None)  # the connection is gone: tells the pipeline to end the call

    async def _handle(self, message):
        if message.data:
            await self._response_queue.put(message.data)
        sc = message.server_content
        if sc:
            if sc.interrupted:
                self._clear_queue()  # user barged in: drop unplayed AI audio
                if self.on_interrupt:
                    await self.on_interrupt()
            if self.on_transcript:
                if sc.input_transcription and sc.input_transcription.text:
                    self.on_transcript("user", sc.input_transcription.text)
                if sc.output_transcription and sc.output_transcription.text:
                    self.on_transcript("ai", sc.output_transcription.text)
        if message.tool_call:
            # Run tools concurrently so a slow webhook doesn't stall audio receive.
            asyncio.create_task(self._run_tools(message.tool_call.function_calls))

    async def _run_tools(self, calls):
        results = await asyncio.gather(*(self._run_tool(c.name, c.args or {}) for c in calls))
        await self.session.send_tool_response(function_responses=[
            types.FunctionResponse(id=c.id, name=c.name, response=r) for c, r in zip(calls, results)
        ])

    async def _run_tool(self, name: str, args: dict) -> dict:
        if name == CONTEXT_TOOL:
            return {"facts_oldest_first": list(self._context)}
        if not self.on_tool_call:
            return {"error": f"unknown tool {name}"}
        return await self.on_tool_call(name, args)

    def _clear_queue(self):
        while not self._response_queue.empty():
            self._response_queue.get_nowait()

    async def send_audio(self, pcm_16khz: bytes):
        try:
            await self.session.send_realtime_input(
                audio=types.Blob(data=pcm_16khz, mime_type="audio/pcm;rate=16000")
            )
        except Exception as e:
            logger.error(f"Error sending audio to Gemini: {e}")

    async def get_response_audio(self) -> bytes | None:
        """The next audio chunk, or None once the connection to Gemini is lost."""
        return await self._response_queue.get()

    async def add_context(self, text: str):
        """Mid-call context (e.g. the page the student opened). The AI looks it up when it needs it."""
        self._context.append(text)

    async def close(self):
        if self._recv_task:
            self._recv_task.cancel()
        await self._stack.aclose()
        logger.info("Gemini session closed")


class EchoClient:
    """No-API-key stand-in: plays the caller's own audio back. Tests WebRTC + gRPC + codec path end to end."""

    output_rate = 16000

    def __init__(self, **_):
        self._queue: asyncio.Queue = asyncio.Queue()

    async def connect(self, system_prompt: str = ""):
        logger.warning("GEMINI_API_KEY not set: running in ECHO mode (you will hear yourself)")

    async def send_audio(self, pcm_16khz: bytes):
        await self._queue.put(pcm_16khz)

    async def get_response_audio(self) -> bytes:
        return await self._queue.get()

    async def add_context(self, text: str):
        pass

    async def close(self):
        pass

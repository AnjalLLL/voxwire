import asyncio
import logging

from voxwire.core.config import settings
from voxwire.core.session_manager import Session, sessions
from voxwire.services import webhooks
from voxwire.services.providers import make_ai_client
from voxwire.services.recorder import Recorder
from voxwire.utils.audio_codec import is_silent

logger = logging.getLogger(__name__)


class AudioPipeline:
    """Moves audio between a media transport (Pion SFU or a phone bridge) and the AI provider.

    The transport needs stream_audio_from_pion(session_id) -> async iter of 16 kHz PCM, and
    stream_audio_to_pion(session_id, async iter of PCM, sample_rate).
    """

    def __init__(self, session: Session, transport, ws, ai=None):
        self.session = session
        self.session_id = session.id
        self.pion = transport
        self.ws = ws
        self.failed = False
        self.silence_timed_out = False
        self._last_sound = 0.0  # event loop time up to which someone was audible
        self._ai_plays_until = 0.0
        self.ai = ai or make_ai_client(
            session.provider,
            api_key=session.provider_api_key,
            model=session.model,
            voice=session.voice,
            language=session.language,
            tools=session.tools,
            on_tool_call=self._tool_call if session.tools else None,
            on_transcript=lambda role, text: sessions.add_transcript(session, role, text),
            on_interrupt=self._interrupted,
        )
        self.recorder = Recorder(session.id, self.ai.output_rate) if session.record else None
        self._tasks = []

    async def _tool_call(self, name: str, args: dict) -> dict:
        logger.info(f"[{self.session_id}] tool call {name}")
        s = self.session
        return await webhooks.call_tool(s.tool_webhook_url, s.id, name, args, s.metadata, s.tool_timeout_seconds)

    async def _interrupted(self):
        """The caller talked over the AI. Transports that buffer audio ahead (phone) can flush it."""
        if settings.SILENCE_TIMEOUT_SECONDS > 0:
            now = asyncio.get_running_loop().time()
            self._ai_plays_until = now
            self._last_sound = min(self._last_sound, now)  # the rest of the AI's audio won't be heard
        clear = getattr(self.pion, "clear_playback", None)
        if clear:
            await clear()

    async def run(self):
        try:
            if self.session.system_prompt:
                await self.ai.connect(system_prompt=self.session.system_prompt)
            else:
                await self.ai.connect()
            self._tasks = [
                asyncio.create_task(self._user_audio_loop()),
                asyncio.create_task(self._ai_audio_loop()),
            ]
            if settings.SILENCE_TIMEOUT_SECONDS > 0:
                self._last_sound = asyncio.get_running_loop().time()
                self._tasks.append(asyncio.create_task(self._silence_watchdog()))
            await asyncio.gather(*self._tasks)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            await self._fail(e)

    async def _fail(self, error) -> None:
        self.failed = True
        logger.error(f"[{self.session_id}] audio pipeline failed: {error}")
        try:
            await self.ws.close(code=1011)
        except RuntimeError:
            pass  # the call is already closing

    async def _silence_watchdog(self):
        """Hang up once neither side has been audible for SILENCE_TIMEOUT_SECONDS."""
        loop = asyncio.get_running_loop()
        while (left := self._last_sound + settings.SILENCE_TIMEOUT_SECONDS - loop.time()) > 0:
            await asyncio.sleep(left)
        self.silence_timed_out = True
        logger.info(f"[{self.session_id}] silence timeout reached")
        try:
            await self.ws.close(code=4409, reason="silence timeout reached")
        except RuntimeError:
            pass  # the call is already closing

    def _heard_user(self, pcm: bytes):
        if settings.SILENCE_TIMEOUT_SECONDS > 0 and not is_silent(pcm):
            self._last_sound = max(self._last_sound, asyncio.get_running_loop().time())

    def _heard_ai(self, pcm: bytes):
        """The AI makes audio faster than it plays, so count it as audible until playback would end."""
        if settings.SILENCE_TIMEOUT_SECONDS <= 0:
            return
        seconds = len(pcm) / 2 / self.ai.output_rate
        self._ai_plays_until = max(self._ai_plays_until, asyncio.get_running_loop().time()) + seconds
        if not is_silent(pcm):
            self._last_sound = max(self._last_sound, self._ai_plays_until)

    async def _user_audio_loop(self):
        """Transport -> AI: user audio (16kHz PCM)"""
        async for pcm_chunk in self.pion.stream_audio_from_pion(self.session_id):
            if self.recorder:
                self.recorder.write("user", pcm_chunk)
            self._heard_user(pcm_chunk)
            await self.ai.send_audio(pcm_chunk)

    async def _ai_audio_loop(self):
        """AI -> transport: one long-lived stream; the transport paces playback in real time"""
        async def chunks():
            while True:
                chunk = await self.ai.get_response_audio()
                if chunk is None:
                    await self._fail("lost the connection to the AI provider")
                    return
                if self.recorder:
                    self.recorder.write("ai", chunk)
                self._heard_ai(chunk)
                yield chunk

        await self.pion.stream_audio_to_pion(self.session_id, chunks(), self.ai.output_rate)

    async def stop(self):
        """Never raises: callers still have to finish the session."""
        for task in self._tasks:
            task.cancel()
        try:
            await asyncio.wait_for(self.ai.close(), 5)
        except Exception as e:
            logger.warning(f"[{self.session_id}] closing the AI connection: {e!r}")
        if self.recorder:
            self.recorder.close()
        logger.info(f"[{self.session_id}] audio pipeline stopped")

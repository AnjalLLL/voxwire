/**
 * Voxwire rooms: people talking to each other (and to an AI agent). No dependencies.
 *
 *   const room = await joinRoom(signalingUrl, { getToken, iceServers, playAudio: true });
 *   room.on('track', ({ identity, track }) => {});   // one MediaStreamTrack per speaker (tracks already here replay)
 *   room.setVolume('ana', 0.3);
 *   room.mute(true);
 *   room.leave();
 *
 * Two peer connections per participant: "pub" (we offer what we send) and "sub" (the server offers
 * what we receive), so offers never collide. See docs/protocol.md.
 */

export const PROTOCOL = 1;

/** Room close codes -> readable reasons. */
export const ROOM_CLOSE_REASONS = {
  1000: 'left',
  1011: 'server_error',
  4000: 'room_ended',
  4001: 'replaced',
  4400: 'unsupported_protocol',
  4401: 'invalid_token',
  4403: 'removed',
  4404: 'unknown_room',
  4430: 'room_full',
  4431: 'server_full',
};

// Closes that reconnecting can't fix.
const FINAL = new Set([1000, 4000, 4001, 4400, 4401, 4403, 4404, 4430, 4431]);
/** An Error from joinRoom(): close code, readable reason, and whether trying again can work. */
const joinError = (message, code, reason, retryable, cause) =>
  Object.assign(new Error(message, cause ? { cause } : undefined), { code, reason, retryable });
const DEFAULT_ICE = [{ urls: 'stun:stun.l.google.com:19302' }];
const SIMULCAST = [
  { rid: 'q', scaleResolutionDownBy: 4, maxBitrate: 150_000 },
  { rid: 'h', scaleResolutionDownBy: 2, maxBitrate: 500_000 },
  { rid: 'f', maxBitrate: 1_500_000 },
];

export class Room {
  constructor(url, opts, env) {
    this.url = url;
    this.opts = opts;
    this.env = env;
    this.state = 'connecting'; // connecting -> connected -> (reconnecting -> connected) -> disconnected
    this.identity = null;
    this.participants = new Map(); // identity -> { identity, name, metadata, muted, ..., tracks: Map<trackSid, info> }
    this.localStream = null;
    this.cameraTrack = null;
    this.screenTrack = null;
    this.mutedByModerator = false;
    this._handlers = {};
    this._muted = false;
    this._published = new Map(); // MediaStreamTrack -> { sender, source }
    this.localAudioError = null; // { reason, error } when the microphone could not be used
    this._playing = new Map(); // trackSid -> { identity, nodes } (playAudio)
    this.droppedTracks = 0; // remote tracks that arrived on a mid the server's offers never named
    this._volume = new Map(); // identity -> 0..1
    this._position = new Map(); // identity -> {x, y, z}
  }

  /**
   * Events: participant_joined, participant_left ({identity}), track ({identity, track, kind, source, trackSid}),
   * track_unpublished, muted / unmuted ({identity, by}), active_speakers (identity[]),
   * connection_quality ({identity: 'excellent'|'good'|'poor'|'lost'}), transcript ({role, identity, text, final}),
   * local_audio_failed / local_video_failed ({reason: 'mic_denied'|'camera_denied'|'no_device'|'device_error', error}),
   * reconnecting, reconnected, disconnected ({reason, code}), error (Error).
   *
   * A new 'track' listener first gets the tracks already received, and a new 'local_audio_failed' listener
   * the failure already seen, so nothing is lost between joinRoom() resolving and on() being called.
   */
  on(event, fn) {
    (this._handlers[event] ||= []).push(fn);
    const past = event === 'track' ? [...this.participants.values()].flatMap(p => [...p.tracks.values()])
      : event === 'local_audio_failed' && this.localAudioError ? [this.localAudioError] : [];
    if (past.length) queueMicrotask(() => past.forEach(d => { if (this._handlers[event]?.includes(fn)) fn(d); }));
    return () => { this._handlers[event] = this._handlers[event].filter(f => f !== fn); };
  }

  _emit(event, data) {
    for (const fn of this._handlers[event] || []) {
      try { fn(data); } catch (e) { console.error(e); }
    }
  }

  get muted() { return this._muted || this.mutedByModerator; }

  /** Mute or unmute your microphone; toggles with no argument. Returns the new muted state. */
  mute(muted = !this._muted) {
    this._muted = muted;
    this.localStream?.getAudioTracks().forEach(t => { t.enabled = !this.muted; });
    this._send({ type: 'mute', muted });
    return this.muted;
  }

  /** Turn your camera on or off. */
  async enableCamera(on = true) {
    if (on && !this.cameraTrack) {
      const stream = await this.env.getUserMedia({ video: this.opts.videoConstraints || { width: 1280, height: 720 } });
      this.cameraTrack = stream.getVideoTracks()[0];
      this._publish(this.cameraTrack, 'camera', this.opts.simulcast === false ? undefined : SIMULCAST);
    } else if (!on && this.cameraTrack) {
      this._unpublish(this.cameraTrack);
      this.cameraTrack.stop();
      this.cameraTrack = null;
    } else return;
    await this._offer();
  }

  /** Start or stop sharing your screen. */
  async shareScreen(on = true) {
    if (on && !this.screenTrack) {
      const stream = await this.env.getDisplayMedia({ video: true });
      this.screenTrack = stream.getVideoTracks()[0];
      this.screenTrack.addEventListener?.('ended', () => this.shareScreen(false));
      this._publish(this.screenTrack, 'screen', [{ maxBitrate: 2_500_000 }]);
    } else if (!on && this.screenTrack) {
      this._unpublish(this.screenTrack);
      this.screenTrack.stop();
      this.screenTrack = null;
    } else return;
    await this._offer();
  }

  /** Pick the video quality you receive for one track: 'high' | 'medium' | 'low' | 'off' (pause). */
  setVideoQuality(trackSid, quality) {
    this._send({ type: 'set_quality', track_sid: trackSid, quality });
  }

  /** Volume (0..1) of one participant's audio. Needs playAudio: true. */
  setVolume(identity, volume) {
    this._volume.set(identity, Math.max(0, Math.min(1, volume)));
    for (const p of this._playing.values()) if (p.identity === identity) this._applyAudio(p);
  }

  /**
   * Place one participant in 3D space (Web Audio PannerNode, HRTF): sound gets quieter with distance and comes
   * from their direction. Use with setListenerPosition(). Needs playAudio: true; tune with opts.panner.
   */
  setPosition(identity, pos) {
    this._position.set(identity, pos);
    for (const p of this._playing.values()) if (p.identity === identity) this._applyAudio(p);
  }

  /** Where you are, and optionally which way you face ({x, y, z} vectors, default facing -z). */
  setListenerPosition(pos, forward = { x: 0, y: 0, z: -1 }, up = { x: 0, y: 1, z: 0 }) {
    const l = this._audioContext().listener;
    if (l.positionX) {
      const t = this._ctx.currentTime;
      for (const [k, v] of [['positionX', pos.x], ['positionY', pos.y], ['positionZ', pos.z ?? 0],
        ['forwardX', forward.x], ['forwardY', forward.y], ['forwardZ', forward.z], ['upX', up.x], ['upY', up.y], ['upZ', up.z]]) {
        l[k].setTargetAtTime(v, t, 0.05);
      }
    } else { l.setPosition(pos.x, pos.y, pos.z ?? 0); l.setOrientation(forward.x, forward.y, forward.z, up.x, up.y, up.z); }
  }

  _audioContext() {
    if (!this._ctx) this._ctx = new this.env.AudioContext();
    if (this._ctx.state === 'suspended') this._ctx.resume().catch(() => {});
    return this._ctx;
  }

  /** playAudio: route one remote audio track through gain (and a panner once positioned) to the speakers. */
  _play(ev) {
    const ctx = this._audioContext();
    const stream = new this.env.MediaStream([ev.track]);
    // Chrome only feeds a remote WebRTC stream into Web Audio while a media element also plays it.
    let el = null;
    if (this.env.Audio) { el = new this.env.Audio(); el.muted = true; el.srcObject = stream; el.play?.().catch(() => {}); }
    const src = ctx.createMediaStreamSource(stream);
    const gain = ctx.createGain();
    src.connect(gain);
    const p = { identity: ev.identity, el, src, gain, panner: null };
    this._stopAudio(ev.trackSid);
    this._playing.set(ev.trackSid, p);
    this._applyAudio(p);
  }

  _applyAudio(p) {
    const t = this._ctx.currentTime;
    p.gain.gain.setTargetAtTime(this._volume.get(p.identity) ?? 1, t, 0.05);
    const pos = this._position.get(p.identity);
    if (pos && !p.panner) {
      p.panner = Object.assign(this._ctx.createPanner(), { panningModel: 'HRTF', distanceModel: 'inverse' }, this.opts.panner);
      p.gain.disconnect();
      p.gain.connect(p.panner).connect(this._ctx.destination);
    } else if (!p.panner && !p.connected) {
      p.gain.connect(this._ctx.destination);
    }
    p.connected = true;
    if (pos) {
      if (p.panner.positionX) {
        p.panner.positionX.setTargetAtTime(pos.x, t, 0.05);
        p.panner.positionY.setTargetAtTime(pos.y, t, 0.05);
        p.panner.positionZ.setTargetAtTime(pos.z ?? 0, t, 0.05);
      } else p.panner.setPosition(pos.x, pos.y, pos.z ?? 0);
    }
  }

  _stopAudio(trackSid) {
    const p = this._playing.get(trackSid);
    if (!p) return;
    this._playing.delete(trackSid);
    try { p.src.disconnect(); p.gain.disconnect(); p.panner?.disconnect(); } catch {}
    if (p.el) p.el.srcObject = null;
  }

  /** Push-to-talk to the room's AI agent: true while the button is held. */
  talkToAgent(active) { this._send({ type: 'agent_talk', active: !!active }); }

  /** Moderators only. */
  muteParticipant(identity, muted = true) { this._send({ type: 'mute_participant', identity, muted }); }
  removeParticipant(identity) { this._send({ type: 'remove_participant', identity }); }

  leave() { this._end('left', 1000); }

  _send(msg) { if (this.ws?.readyState === 1) this.ws.send(JSON.stringify(msg)); }

  _end(reason, code) {
    if (this.state === 'disconnected') return;
    this.state = 'disconnected';
    clearTimeout(this._retryTimer);
    this._teardown(code ?? 1000);
    if (this._ownStream) this.localStream?.getTracks().forEach(t => t.stop());
    this.cameraTrack?.stop();
    this.screenTrack?.stop();
    for (const sid of [...this._playing.keys()]) this._stopAudio(sid);
    this._ctx?.close?.().catch(() => {});
    this._emit('disconnected', { reason, code });
  }

  _teardown(code) {
    const ws = this.ws;
    this.ws = null;
    if (ws) { ws.onclose = ws.onmessage = ws.onopen = null; if (ws.readyState <= 1) ws.close(code === 1000 ? 1000 : undefined); }
    try { this.pub?.close(); } catch {}
    try { this.sub?.close(); } catch {}
    this.pub = this.sub = null;
  }

  _publish(track, source, sendEncodings) {
    const init = { direction: 'sendonly', streams: [this.localStream || new this.env.MediaStream([track])] };
    if (sendEncodings) init.sendEncodings = sendEncodings;
    const t = this.pub.addTransceiver(track, init);
    this._published.set(track, { sender: t.sender, source });
  }

  _unpublish(track) {
    const p = this._published.get(track);
    if (p) { this.pub.removeTrack(p.sender); this._published.delete(track); }
  }

  /** (Re)negotiate what we send. One offer at a time: each waits for the previous answer. */
  _offer() {
    this._offering = (this._offering || Promise.resolve()).then(async () => {
      if (!this.pub) return;
      const offer = await this.pub.createOffer();
      await this.pub.setLocalDescription(offer);
      const sources = {};
      for (const t of this.pub.getTransceivers()) {
        const p = t.sender?.track && this._published.get(t.sender.track);
        if (p && t.mid != null) sources[t.mid] = p.source;
      }
      const answered = new Promise(resolve => { this._answered = resolve; });
      this._send({ type: 'offer', target: 'pub', sdp: offer.sdp, sources });
      await answered;
    }).catch(e => this._emit('error', e));
    return this._offering;
  }

  _participant(p) {
    return {
      identity: p.identity, name: p.name, metadata: p.metadata || {}, isAgent: !!p.is_agent,
      isModerator: !!p.is_moderator, muted: !!p.muted, mutedByModerator: !!p.muted_by_moderator,
      audioTrack: null, videoTrack: null, screenTrack: null, tracks: new Map(),
    };
  }

  /** One connection attempt: WebSocket, join, both peer connections. Resolves on "joined". */
  _connect() {
    return new Promise((resolve, reject) => {
      const env = this.env;
      const ws = this.ws = new env.WebSocket(this.url);
      const ice = { iceServers: this.opts.iceServers?.length ? this.opts.iceServers : DEFAULT_ICE };
      const pub = this.pub = new env.RTCPeerConnection(ice);
      const sub = this.sub = new env.RTCPeerConnection(ice);
      const pending = { pub: [], sub: [] };
      const mids = {}; // sub mid -> track info, from the server's offers
      let chain = Promise.resolve();
      let joined = false;
      let tokenError = null;

      for (const [target, pc] of [['pub', pub], ['sub', sub]]) {
        pc.onicecandidate = e => { if (e.candidate) this._send({ type: 'ice-candidate', target, candidate: e.candidate }); };
        pc.oniceconnectionstatechange = () => {
          if (pc.iceConnectionState === 'failed' && this.ws === ws) this._lost(ws, 'ice_failed');
        };
      }
      sub.ontrack = e => {
        const info = mids[e.transceiver?.mid];
        if (!info) {
          this.droppedTracks++;
          console.warn(`voxwire: dropped a remote ${e.track?.kind} track on unknown mid ${e.transceiver?.mid}`);
          return;
        }
        // a track can beat its participant_joined: keep it on a placeholder so on('track') still replays it
        if (!this.participants.has(info.identity)) this.participants.set(info.identity, this._participant({ identity: info.identity }));
        const p = this.participants.get(info.identity);
        const ev = { identity: info.identity, track: e.track, kind: info.kind, source: info.source, trackSid: info.track_sid };
        p.tracks.set(info.track_sid, ev);
        if (info.source === 'screen') p.screenTrack = e.track;
        else if (info.kind === 'audio') p.audioTrack = e.track;
        else p.videoTrack = e.track;
        if (info.kind === 'audio' && this.opts.playAudio) this._play(ev);
        if (info.kind === 'video' && this.opts.defaultVideoQuality && this.opts.defaultVideoQuality !== 'high') {
          this.setVideoQuality(info.track_sid, this.opts.defaultVideoQuality);
        }
        this._emit('track', ev);
      };

      const addCandidate = async (target, c) => {
        const pc = target === 'sub' ? sub : pub;
        if (!pc.remoteDescription) pending[target].push(c); // trickle can beat the description
        else await pc.addIceCandidate(c);
      };
      const flush = async target => {
        const pc = target === 'sub' ? sub : pub;
        for (const c of pending[target].splice(0)) await pc.addIceCandidate(c);
      };

      const handle = async msg => {
        switch (msg.type) {
          case 'joined': {
            joined = true;
            this.identity = msg.participant.identity;
            this.roomId = msg.room_id;
            this.roomName = msg.room_name;
            this.roomMetadata = msg.room_metadata;
            this.mutedByModerator = !!msg.participant.muted_by_moderator;
            const before = new Set(this.participants.keys());
            this.participants = new Map(msg.participants.map(p => [p.identity, this._participant(p)]));
            for (const id of before) if (!this.participants.has(id)) this._emit('participant_left', { identity: id });
            this._published.clear();
            for (const sid of [...this._playing.keys()]) this._stopAudio(sid); // a rejoin brings new tracks
            if (msg.participant.can_publish) {
              if (!this.localStream && this.opts.audio !== false) {
                // a blocked or missing microphone doesn't fail the join: you stay in the room as a listener
                this.localStream = this.opts.stream || await this._media('audio', { audio: { echoCancellation: true, noiseSuppression: true } });
                this._ownStream = !this.opts.stream;
              }
              this.localStream?.getAudioTracks().forEach(t => { t.enabled = !this.muted; this._publish(t, 'microphone'); });
              if (this.opts.video && !this._cameraAsked) { // don't await an offer here: its answer comes through this queue
                this._cameraAsked = true;
                this.cameraTrack = (await this._media('video', { video: this.opts.videoConstraints || { width: 1280, height: 720 } }))?.getVideoTracks()[0] || null;
              }
              if (this.cameraTrack) this._publish(this.cameraTrack, 'camera', this.opts.simulcast === false ? undefined : SIMULCAST);
              if (this.screenTrack) this._publish(this.screenTrack, 'screen', [{ maxBitrate: 2_500_000 }]);
              this._offering = null;
              if (this._published.size) this._offer();
              if (this._muted) this._send({ type: 'mute', muted: true });
            }
            resolve(this);
            break;
          }
          case 'answer':
            await pub.setRemoteDescription({ type: 'answer', sdp: msg.sdp });
            await flush('pub');
            this._answered?.();
            break;
          case 'offer':
            Object.assign(mids, msg.tracks || {});
            await sub.setRemoteDescription({ type: 'offer', sdp: msg.sdp });
            await flush('sub');
            await sub.setLocalDescription(await sub.createAnswer());
            this._send({ type: 'answer', target: 'sub', sdp: sub.localDescription.sdp });
            break;
          case 'ice-candidate':
            await addCandidate(msg.target, msg.candidate);
            break;
          case 'participant_joined': {
            const prev = this.participants.get(msg.participant.identity), np = this._participant(msg.participant);
            if (prev) for (const k of ['tracks', 'audioTrack', 'videoTrack', 'screenTrack']) np[k] = prev[k];
            this.participants.set(msg.participant.identity, np);
            this._emit('participant_joined', np);
            break;
          }
          case 'participant_left':
            for (const [sid, a] of this._playing) if (a.identity === msg.identity) this._stopAudio(sid);
            this.participants.delete(msg.identity);
            this._emit('participant_left', { identity: msg.identity });
            break;
          case 'track_unpublished': {
            const p = this.participants.get(msg.identity);
            const t = p?.tracks.get(msg.track_sid);
            if (t) {
              p.tracks.delete(msg.track_sid);
              for (const k of ['audioTrack', 'videoTrack', 'screenTrack']) if (p[k] === t.track) p[k] = null;
            }
            this._stopAudio(msg.track_sid);
            this._emit('track_unpublished', { identity: msg.identity, trackSid: msg.track_sid, kind: msg.kind, source: msg.source });
            break;
          }
          case 'muted': case 'unmuted': {
            const muted = msg.type === 'muted';
            if (msg.identity === this.identity && msg.by === 'moderator') {
              this.mutedByModerator = muted;
              this.localStream?.getAudioTracks().forEach(t => { t.enabled = !this.muted; });
            }
            const p = this.participants.get(msg.identity);
            if (p) { p.muted = muted; if (msg.by === 'moderator') p.mutedByModerator = muted; }
            this._emit(msg.type, { identity: msg.identity, by: msg.by });
            break;
          }
          case 'active_speakers': this._emit('active_speakers', msg.identities); break;
          case 'connection_quality': this._emit('connection_quality', msg.qualities); break;
          case 'transcript':
            this._emit('transcript', { role: msg.role, identity: msg.identity, text: msg.text, final: msg.final });
            break;
          case 'track_published': break; // the track itself arrives with the next offer
          case 'removed': case 'room_ended': this._emit(msg.type, {}); break;
          case 'error': this._emit('error', new Error(msg.message)); break;
        }
      };

      ws.onopen = async () => {
        let token = this.opts.token;
        try {
          if (this.opts.getToken) token = await this.opts.getToken();
        } catch (e) {
          tokenError = e;
          this._emit('error', e);
          return ws.close(); // counts as a dropped connection: retried with backoff
        }
        if (this.ws === ws) ws.send(JSON.stringify({ type: 'join', token, protocol: PROTOCOL }));
      };
      ws.onmessage = e => {
        chain = chain.then(() => handle(JSON.parse(e.data))).catch(err => this._emit('error', err));
      };
      ws.onclose = e => {
        if (this.ws !== ws) return;
        if (!joined) {
          this._teardown(e.code);
          const reason = tokenError ? 'token_error' : ROOM_CLOSE_REASONS[e.code] || 'disconnected';
          reject(joinError(`could not join: ${reason}${tokenError ? ` (${tokenError.message})` : ''}`,
            e.code, reason, !!tokenError || !FINAL.has(e.code), tokenError));
        } else if (FINAL.has(e.code)) {
          this._end(ROOM_CLOSE_REASONS[e.code], e.code);
        } else {
          this._lost(ws, ROOM_CLOSE_REASONS[e.code] || 'disconnected');
        }
      };
    });
  }

  /** getUserMedia that reports failure as local_<kind>_failed instead of throwing. */
  async _media(kind, constraints) {
    try {
      return await this.env.getUserMedia(constraints);
    } catch (error) {
      const name = error?.name;
      const reason = name === 'NotAllowedError' || name === 'SecurityError' ? (kind === 'audio' ? 'mic_denied' : 'camera_denied')
        : name === 'NotFoundError' || name === 'OverconstrainedError' ? 'no_device' : 'device_error';
      const info = { reason, error };
      if (kind === 'audio') this.localAudioError = info;
      this._emit(`local_${kind}_failed`, info);
      return null;
    }
  }

  /** The connection dropped: rejoin (with a fresh pass from getToken, if given), backing off, unless reconnect is off. */
  _lost(ws, reason) {
    if (this.ws !== ws) return;
    if (this.opts.reconnect === false) return this._end(reason, 1006);
    this._teardown(1006);
    this.state = 'reconnecting';
    this._emit('reconnecting', { reason });
    let attempt = 0;
    const retry = () => {
      if (this.state !== 'reconnecting') return;
      if (attempt >= (this.opts.reconnectAttempts ?? 6)) return this._end(reason, 1006);
      this._retryTimer = setTimeout(async () => {
        attempt++;
        try {
          await this._connect();
          this.state = 'connected';
          this._emit('reconnected', {});
        } catch (e) {
          if (FINAL.has(e.code)) this._end(ROOM_CLOSE_REASONS[e.code], e.code);
          else retry();
        }
      }, Math.min(500 * 2 ** attempt, 8000));
    };
    retry();
  }
}

/**
 * Join a room. Resolves once you are in (media connects right after); rejects if the pass is refused.
 * @param {string} signalingUrl  wss://your-voxwire/ws/room/{room_id}
 * @param {object} opts
 * @param {string} [opts.token]  the room pass from your backend (POST /api/room/{id}/token)
 * @param {() => Promise<string>} [opts.getToken]  fetches a fresh pass for every join and rejoin; use instead of
 *   token so a reconnect after the pass expired still works
 * @param {boolean} [opts.playAudio=false]  play everyone's audio through Web Audio; enables setVolume/setPosition
 * @param {object} [opts.panner]  PannerNode settings for setPosition, e.g. {refDistance: 50, rolloffFactor: 1}
 * @param {RTCIceServer[]} [opts.iceServers]
 * @param {boolean} [opts.audio=true]  publish your microphone (when the pass allows publishing)
 * @param {boolean} [opts.video=false]  publish your camera
 * @param {MediaStream} [opts.stream]  your own microphone stream
 * @param {boolean} [opts.simulcast=true]  send three camera qualities so each viewer gets what it needs
 * @param {'high'|'medium'|'low'} [opts.defaultVideoQuality='high']
 * @param {boolean} [opts.reconnect=true]
 * @param {number} [opts.joinAttempts=3]  tries for the first join when the failure is temporary (network, 5xx, getToken)
 * @param {number} [opts.timeoutMs=15000]  for the whole join, retries included
 * Rejects with an Error carrying {code, reason, retryable}, e.g. reason 'invalid_token' (retryable false).
 */
export function joinRoom(signalingUrl, opts = {}) {
  const env = {
    WebSocket: opts.WebSocket || globalThis.WebSocket,
    RTCPeerConnection: opts.RTCPeerConnection || globalThis.RTCPeerConnection,
    MediaStream: opts.MediaStream || globalThis.MediaStream,
    getUserMedia: opts.getUserMedia || (c => globalThis.navigator.mediaDevices.getUserMedia(c)),
    getDisplayMedia: opts.getDisplayMedia || (c => globalThis.navigator.mediaDevices.getDisplayMedia(c)),
    AudioContext: opts.AudioContext || globalThis.AudioContext || globalThis.webkitAudioContext,
    Audio: opts.Audio || globalThis.Audio,
  };
  const room = new Room(signalingUrl, opts, env);
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => {
      room._end('timeout');
      reject(joinError('timed out joining the room', undefined, 'timeout', true));
    }, opts.timeoutMs ?? 15000);
  });
  const attempts = async () => {
    for (let n = 1; ; n++) {
      try {
        return await room._connect();
      } catch (e) {
        if (!e.retryable || n >= (opts.joinAttempts ?? 3)) throw e;
        await new Promise(r => setTimeout(r, 500 * 2 ** (n - 1)));
        if (room.state === 'disconnected') throw e; // timed out meanwhile
      }
    }
  };
  return Promise.race([attempts(), timeout]).then(r => {
    clearTimeout(timer);
    r.state = 'connected';
    return r;
  }, e => { clearTimeout(timer); room.state = 'disconnected'; throw e; });
}

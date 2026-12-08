/**
 * Voxwire rooms: people talking to each other (and to an AI agent). No dependencies.
 *
 *   const room = await joinRoom(signalingUrl, { token, iceServers });
 *   room.on('track', ({ identity, track }) => {});   // one MediaStreamTrack per speaker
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
  }

  /**
   * Events: participant_joined, participant_left ({identity}), track ({identity, track, kind, source, trackSid}),
   * track_unpublished, muted / unmuted ({identity, by}), active_speakers (identity[]),
   * connection_quality ({identity: 'excellent'|'good'|'poor'|'lost'}), transcript ({role, identity, text, final}),
   * reconnecting, reconnected, disconnected ({reason, code}), error (Error).
   */
  on(event, fn) {
    (this._handlers[event] ||= []).push(fn);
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

      for (const [target, pc] of [['pub', pub], ['sub', sub]]) {
        pc.onicecandidate = e => { if (e.candidate) this._send({ type: 'ice-candidate', target, candidate: e.candidate }); };
        pc.oniceconnectionstatechange = () => {
          if (pc.iceConnectionState === 'failed' && this.ws === ws) this._lost(ws, 'ice_failed');
        };
      }
      sub.ontrack = e => {
        const info = mids[e.transceiver?.mid];
        if (!info) return;
        const p = this.participants.get(info.identity);
        const ev = { identity: info.identity, track: e.track, kind: info.kind, source: info.source, trackSid: info.track_sid };
        if (p) {
          p.tracks.set(info.track_sid, ev);
          if (info.source === 'screen') p.screenTrack = e.track;
          else if (info.kind === 'audio') p.audioTrack = e.track;
          else p.videoTrack = e.track;
        }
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
            if (msg.participant.can_publish) {
              if (!this.localStream && this.opts.audio !== false) {
                this.localStream = this.opts.stream || await env.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
                this._ownStream = !this.opts.stream;
              }
              this.localStream?.getAudioTracks().forEach(t => { t.enabled = !this.muted; this._publish(t, 'microphone'); });
              if (this.opts.video && !this._cameraAsked) { // don't await an offer here: its answer comes through this queue
                this._cameraAsked = true;
                this.cameraTrack = (await env.getUserMedia({ video: this.opts.videoConstraints || { width: 1280, height: 720 } })).getVideoTracks()[0];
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
          case 'participant_joined':
            this.participants.set(msg.participant.identity, this._participant(msg.participant));
            this._emit('participant_joined', this.participants.get(msg.participant.identity));
            break;
          case 'participant_left':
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

      ws.onopen = () => ws.send(JSON.stringify({ type: 'join', token: this.opts.token, protocol: PROTOCOL }));
      ws.onmessage = e => {
        chain = chain.then(() => handle(JSON.parse(e.data))).catch(err => this._emit('error', err));
      };
      ws.onclose = e => {
        if (this.ws !== ws) return;
        if (!joined) {
          this._teardown(e.code);
          reject(Object.assign(new Error(`could not join: ${ROOM_CLOSE_REASONS[e.code] || 'disconnected'}`), { code: e.code }));
        } else if (FINAL.has(e.code)) {
          this._end(ROOM_CLOSE_REASONS[e.code], e.code);
        } else {
          this._lost(ws, ROOM_CLOSE_REASONS[e.code] || 'disconnected');
        }
      };
    });
  }

  /** The connection dropped: rejoin with the same pass, backing off, unless reconnect is off. */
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
 * @param {string} opts.token  the room pass from your backend (POST /api/room/{id}/token)
 * @param {RTCIceServer[]} [opts.iceServers]
 * @param {boolean} [opts.audio=true]  publish your microphone (when the pass allows publishing)
 * @param {boolean} [opts.video=false]  publish your camera
 * @param {MediaStream} [opts.stream]  your own microphone stream
 * @param {boolean} [opts.simulcast=true]  send three camera qualities so each viewer gets what it needs
 * @param {'high'|'medium'|'low'} [opts.defaultVideoQuality='high']
 * @param {boolean} [opts.reconnect=true]
 * @param {number} [opts.timeoutMs=15000]
 */
export function joinRoom(signalingUrl, opts = {}) {
  const env = {
    WebSocket: opts.WebSocket || globalThis.WebSocket,
    RTCPeerConnection: opts.RTCPeerConnection || globalThis.RTCPeerConnection,
    MediaStream: opts.MediaStream || globalThis.MediaStream,
    getUserMedia: opts.getUserMedia || (c => globalThis.navigator.mediaDevices.getUserMedia(c)),
    getDisplayMedia: opts.getDisplayMedia || (c => globalThis.navigator.mediaDevices.getDisplayMedia(c)),
  };
  const room = new Room(signalingUrl, opts, env);
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => { room._end('timeout'); reject(new Error('timed out joining the room')); }, opts.timeoutMs ?? 15000);
  });
  return Promise.race([room._connect(), timeout]).then(r => {
    clearTimeout(timer);
    r.state = 'connected';
    return r;
  }, e => { clearTimeout(timer); room.state = 'disconnected'; throw e; });
}

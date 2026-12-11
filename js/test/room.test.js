import { test } from 'node:test';
import assert from 'node:assert/strict';
import { joinRoom } from '../src/index.js';

class FakeTrack {
  constructor(kind = 'audio') { this.kind = kind; this.enabled = true; this.stopped = false; }
  stop() { this.stopped = true; }
}
class FakeStream {
  constructor(tracks = [new FakeTrack()]) { this.tracks = tracks; }
  getTracks() { return this.tracks; }
  getAudioTracks() { return this.tracks.filter(t => t.kind === 'audio'); }
  getVideoTracks() { return this.tracks.filter(t => t.kind === 'video'); }
}

class FakeWS {
  static all = [];
  readyState = 0; sent = [];
  constructor(url) { this.url = url; FakeWS.all.push(this); queueMicrotask(() => { this.readyState = 1; this.onopen?.(); }); }
  send(m) { this.sent.push(JSON.parse(m)); }
  close(code = 1000) { if (this.readyState > 1) return; this.readyState = 3; this.onclose?.({ code }); }
  serverClose(code) { this.readyState = 3; this.onclose?.({ code }); }
  serverSend(obj) { this.onmessage?.({ data: JSON.stringify(obj) }); }
  ofType(t) { return this.sent.filter(m => m.type === t); }
}

class FakePC {
  static all = [];
  transceivers = []; remoteDescription = null; localDescription = null; candidates = []; closed = false;
  constructor(cfg) { this.cfg = cfg; FakePC.all.push(this); }
  addTransceiver(track, init) {
    const t = { mid: String(this.transceivers.length), sender: { track }, init };
    this.transceivers.push(t);
    return t;
  }
  removeTrack(sender) { sender.track = null; }
  getTransceivers() { return this.transceivers; }
  async createOffer() { return { type: 'offer', sdp: `offer ${this.transceivers.length}` }; }
  async createAnswer() { return { type: 'answer', sdp: 'answer' }; }
  async setLocalDescription(d) { this.localDescription = d; }
  async setRemoteDescription(d) { this.remoteDescription = d; }
  async addIceCandidate(c) { this.candidates.push(c); }
  close() { this.closed = true; }
}

const tick = (ms = 0) => new Promise(r => setTimeout(r, ms));
const env = (extra = {}) => ({
  WebSocket: FakeWS, RTCPeerConnection: FakePC, MediaStream: FakeStream,
  getUserMedia: async c => new FakeStream([new FakeTrack(c.video ? 'video' : 'audio')]),
  getDisplayMedia: async () => new FakeStream([new FakeTrack('video')]),
  ...extra,
});
const joined = (extra = {}) => ({
  type: 'joined', protocol: 1, room_id: 'r1', participant: { identity: 'me', can_publish: true },
  participants: [{ identity: 'teacher', name: 'Ms. K', is_moderator: true }], ...extra,
});

async function join(opts = {}) {
  FakeWS.all = []; FakePC.all = [];
  const p = joinRoom('ws://x/ws/room/r1', { token: 'T', ...env(), ...opts });
  await tick();
  const ws = FakeWS.all.at(-1);
  ws.serverSend(joined(opts.joined));
  const room = await p;
  await tick();
  return { room, ws, pub: FakePC.all[0], sub: FakePC.all[1] };
}

test('joins with the token in the first message and publishes the mic', async () => {
  const { room, ws, pub } = await join();
  assert.deepEqual(ws.sent[0], { type: 'join', token: 'T', protocol: 1 });
  assert.equal(ws.url, 'ws://x/ws/room/r1');
  assert.equal(room.identity, 'me');
  assert.equal(room.participants.get('teacher').name, 'Ms. K');
  const offer = ws.ofType('offer')[0];
  assert.equal(offer.target, 'pub');
  assert.deepEqual(offer.sources, { 0: 'microphone' });
  assert.equal(pub.transceivers[0].init.direction, 'sendonly');
  ws.serverSend({ type: 'answer', target: 'pub', sdp: 'ans' });
  await tick();
  assert.equal(pub.remoteDescription.sdp, 'ans');
  room.leave();
});

test('answers server offers and labels each remote track with its speaker', async () => {
  const { room, ws, sub } = await join();
  const tracks = [];
  room.on('track', t => tracks.push(t));
  ws.serverSend({ type: 'ice-candidate', target: 'sub', candidate: { candidate: 'early' } }); // before the offer
  ws.serverSend({ type: 'offer', target: 'sub', sdp: 'o1', tracks: {
    a: { track_sid: 'TR_1', identity: 'teacher', kind: 'audio', source: 'microphone' },
    b: { track_sid: 'TR_2', identity: 'teacher', kind: 'video', source: 'screen' },
  } });
  await tick();
  assert.deepEqual(sub.candidates, [{ candidate: 'early' }]);
  assert.deepEqual(ws.ofType('answer')[0], { type: 'answer', target: 'sub', sdp: 'answer' });
  const mic = new FakeTrack(), screen = new FakeTrack('video');
  sub.ontrack({ transceiver: { mid: 'a' }, track: mic });
  sub.ontrack({ transceiver: { mid: 'b' }, track: screen });
  assert.deepEqual(tracks.map(t => [t.identity, t.source, t.trackSid]), [['teacher', 'microphone', 'TR_1'], ['teacher', 'screen', 'TR_2']]);
  const teacher = room.participants.get('teacher');
  assert.equal(teacher.audioTrack, mic);
  assert.equal(teacher.screenTrack, screen);

  const gone = [];
  room.on('track_unpublished', e => gone.push(e.trackSid));
  ws.serverSend({ type: 'track_unpublished', identity: 'teacher', track_sid: 'TR_2', kind: 'video', source: 'screen' });
  await tick();
  assert.deepEqual(gone, ['TR_2']);
  assert.equal(teacher.screenTrack, null);
  room.leave();
});

test('participant, mute, speaker and caption events', async () => {
  const { room, ws } = await join();
  const seen = [];
  for (const e of ['participant_joined', 'participant_left', 'muted', 'active_speakers', 'transcript', 'connection_quality']) {
    room.on(e, d => seen.push([e, d]));
  }
  ws.serverSend({ type: 'participant_joined', participant: { identity: 'kid', name: 'Kid' } });
  ws.serverSend({ type: 'muted', identity: 'kid', by: 'kid' });
  ws.serverSend({ type: 'active_speakers', identities: ['teacher'] });
  ws.serverSend({ type: 'transcript', role: 'user', identity: 'kid', text: 'hi', final: true });
  ws.serverSend({ type: 'connection_quality', qualities: { kid: 'poor' } });
  ws.serverSend({ type: 'participant_left', identity: 'kid' });
  await tick();
  assert.deepEqual(seen.map(s => s[0]), ['participant_joined', 'muted', 'active_speakers', 'transcript', 'connection_quality', 'participant_left']);
  assert.equal(seen[0][1].name, 'Kid');
  assert.deepEqual(seen[3][1], { role: 'user', identity: 'kid', text: 'hi', final: true });
  assert.equal(room.participants.has('kid'), false);

  assert.equal(room.mute(true), true);
  assert.equal(room.localStream.getAudioTracks()[0].enabled, false);
  assert.deepEqual(ws.ofType('mute').at(-1), { type: 'mute', muted: true });
  room.mute(false);
  ws.serverSend({ type: 'muted', identity: 'me', by: 'moderator' });
  await tick();
  assert.equal(room.muted, true, 'a moderator mute holds even after unmuting yourself');
  assert.equal(room.localStream.getAudioTracks()[0].enabled, false);

  room.talkToAgent(true);
  room.muteParticipant('kid');
  room.removeParticipant('kid');
  room.setVideoQuality('TR_9', 'off');
  assert.deepEqual(ws.sent.slice(-4).map(m => m.type), ['agent_talk', 'mute_participant', 'remove_participant', 'set_quality']);
  room.leave();
});

test('camera and screen share renegotiate, one offer at a time', async () => {
  const { room, ws, pub } = await join();
  ws.serverSend({ type: 'answer', target: 'pub', sdp: 'a1' });
  await tick();
  const cam = room.enableCamera(true);
  await tick();
  const offer = ws.ofType('offer').at(-1);
  assert.deepEqual(offer.sources, { 0: 'microphone', 1: 'camera' });
  assert.equal(pub.transceivers[1].init.sendEncodings.length, 3, 'camera is simulcast');
  const share = room.shareScreen(true);
  await tick();
  assert.equal(ws.ofType('offer').length, 2, 'the screen offer waits for the camera answer');
  ws.serverSend({ type: 'answer', target: 'pub', sdp: 'a2' });
  await cam;
  await tick();
  assert.equal(ws.ofType('offer').length, 3);
  assert.equal(ws.ofType('offer').at(-1).sources[2], 'screen');
  ws.serverSend({ type: 'answer', target: 'pub', sdp: 'a3' });
  await share;
  room.leave();
  assert.equal(room.cameraTrack.stopped, true, 'leaving stops the camera');
});

test('reconnects after a dropped connection, but not after removal', async () => {
  const { room, ws } = await join();
  const events = [];
  room.on('reconnecting', () => events.push('reconnecting'));
  room.on('reconnected', () => events.push('reconnected'));
  room.on('disconnected', e => events.push(e.reason));
  ws.serverClose(1006);
  await tick(600);
  const ws2 = FakeWS.all.at(-1);
  assert.notEqual(ws2, ws);
  assert.deepEqual(ws2.sent[0], { type: 'join', token: 'T', protocol: 1 });
  ws2.serverSend(joined());
  await tick();
  assert.deepEqual(events, ['reconnecting', 'reconnected']);
  assert.equal(room.state, 'connected');
  assert.equal(ws2.ofType('offer').length, 1, 'republishes the mic on the new connection');

  ws2.serverClose(4403);
  await tick();
  assert.deepEqual(events, ['reconnecting', 'reconnected', 'removed']);
  assert.equal(room.state, 'disconnected');
});

test('a refused pass rejects joinRoom with the reason', async () => {
  FakeWS.all = [];
  const p = joinRoom('ws://x/ws/room/r1', { token: 'bad', ...env() });
  await tick();
  FakeWS.all.at(-1).serverClose(4401);
  await assert.rejects(p, e => e.reason === 'invalid_token' && e.code === 4401 && e.retryable === false);
  assert.equal(FakeWS.all.length, 1); // never retried
});

test('a temporary join failure is retried, then succeeds', async () => {
  FakeWS.all = [];
  const p = joinRoom('ws://x/ws/room/r1', { token: 'T', ...env() });
  await tick();
  FakeWS.all.at(-1).serverClose(1011);
  await tick(600);
  assert.equal(FakeWS.all.length, 2);
  FakeWS.all.at(-1).serverSend(joined());
  assert.equal((await p).identity, 'me');
});

test('a failing getToken rejects with token_error after its attempts', async () => {
  FakeWS.all = [];
  let calls = 0;
  const p = joinRoom('ws://x/ws/room/r1', { getToken: async () => { calls++; throw new Error('Internal Server Error'); },
    joinAttempts: 2, ...env() });
  await assert.rejects(p, e => e.reason === 'token_error' && e.retryable && e.cause.message === 'Internal Server Error');
  assert.equal(calls, 2);
});

test('a listen-only pass never asks for the microphone', async () => {
  let asked = false;
  const { room, ws } = await join({ getUserMedia: async () => { asked = true; return new FakeStream(); },
    joined: { participant: { identity: 'me', can_publish: false } } });
  assert.equal(asked, false);
  assert.equal(ws.ofType('offer').length, 0);
  room.leave();
});

test('getToken fetches a fresh pass for every join and rejoin', async () => {
  let n = 0;
  const { room, ws } = await join({ token: undefined, getToken: async () => `T${++n}` });
  assert.deepEqual(ws.sent[0], { type: 'join', token: 'T1', protocol: 1 });
  ws.serverClose(1006);
  await tick(600);
  assert.equal(FakeWS.all.at(-1).sent[0].token, 'T2');
  room.leave();
});

test('a blocked microphone joins as a listener and says why, even to a late listener', async () => {
  const denied = Object.assign(new Error('denied'), { name: 'NotAllowedError' });
  const { room, ws } = await join({ getUserMedia: async () => { throw denied; } });
  assert.equal(room.state, 'connected');
  assert.equal(room.localStream, null);
  assert.equal(ws.ofType('offer').length, 0, 'nothing to publish');
  const seen = [];
  room.on('local_audio_failed', e => seen.push(e.reason));
  await tick();
  assert.deepEqual(seen, ['mic_denied']);
  assert.equal(room.localAudioError.error, denied);
  room.leave();
});

test('tracks that arrived before on("track") are replayed to it, once', async () => {
  const { room, ws, sub } = await join();
  ws.serverSend({ type: 'offer', target: 'sub', sdp: 'o1', tracks: {
    a: { track_sid: 'TR_1', identity: 'teacher', kind: 'audio', source: 'microphone' } } });
  await tick();
  sub.ontrack({ transceiver: { mid: 'a' }, track: new FakeTrack() });
  const seen = [];
  room.on('track', t => seen.push(t.trackSid));
  await tick();
  assert.deepEqual(seen, ['TR_1']);
  room.leave();
});

test('a track on a mid no offer named is counted in droppedTracks', async () => {
  const { room, sub } = await join();
  const warn = console.warn; console.warn = () => {};
  try { sub.ontrack({ transceiver: { mid: 'zz' }, track: new FakeTrack() }); } finally { console.warn = warn; }
  assert.equal(room.droppedTracks, 1);
  room.leave();
});

test('a track that beats its participant_joined is kept and replayed', async () => {
  const { room, ws, sub } = await join();
  ws.serverSend({ type: 'offer', target: 'sub', sdp: 'o1', tracks: {
    a: { track_sid: 'TR_9', identity: 'late', kind: 'audio', source: 'microphone' } } });
  await tick();
  const mic = new FakeTrack();
  sub.ontrack({ transceiver: { mid: 'a' }, track: mic });
  ws.serverSend({ type: 'participant_joined', participant: { identity: 'late', name: 'Late' } });
  await tick();
  assert.equal(room.participants.get('late').name, 'Late');
  assert.equal(room.participants.get('late').audioTrack, mic);
  const seen = [];
  room.on('track', t => seen.push(t.trackSid));
  await tick();
  assert.deepEqual(seen, ['TR_9']);
  room.leave();
});

test('playAudio routes each speaker through gain and, once positioned, a panner', async () => {
  const param = () => ({ value: 1, setTargetAtTime(v) { this.value = v; } });
  const node = extra => ({ connections: [], connect(n) { this.connections.push(n); return n; }, disconnect() { this.connections = []; }, ...extra });
  class FakeCtx {
    static last; currentTime = 0; state = 'running'; destination = node(); listener = { positionX: param(), positionY: param(),
      positionZ: param(), forwardX: param(), forwardY: param(), forwardZ: param(), upX: param(), upY: param(), upZ: param() };
    constructor() { FakeCtx.last = this; }
    createMediaStreamSource() { return node(); }
    createGain() { return node({ gain: param() }); }
    createPanner() { return node({ positionX: param(), positionY: param(), positionZ: param() }); }
    async close() {}
  }
  const { room, ws, sub } = await join({ playAudio: true, AudioContext: FakeCtx, Audio: null, panner: { refDistance: 50 } });
  ws.serverSend({ type: 'offer', target: 'sub', sdp: 'o1', tracks: {
    a: { track_sid: 'TR_1', identity: 'teacher', kind: 'audio', source: 'microphone' } } });
  await tick();
  sub.ontrack({ transceiver: { mid: 'a' }, track: new FakeTrack() });
  const p = room._playing.get('TR_1');
  assert.deepEqual(p.gain.connections, [FakeCtx.last.destination]);
  room.setVolume('teacher', 0.25);
  assert.equal(p.gain.gain.value, 0.25);
  room.setPosition('teacher', { x: 3, y: 4 });
  assert.equal(p.gain.connections[0], p.panner);
  assert.equal(p.panner.refDistance, 50);
  assert.deepEqual([p.panner.positionX.value, p.panner.positionY.value, p.panner.positionZ.value], [3, 4, 0]);
  room.setListenerPosition({ x: 1, y: 1 });
  assert.equal(FakeCtx.last.listener.positionX.value, 1);
  ws.serverSend({ type: 'track_unpublished', identity: 'teacher', track_sid: 'TR_1', kind: 'audio', source: 'microphone' });
  await tick();
  assert.equal(room._playing.size, 0);
  room.leave();
});

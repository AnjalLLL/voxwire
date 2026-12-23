export type EndReason =
  | 'hangup' | 'server_error' | 'ended_by_api' | 'invalid_token' | 'unknown_session'
  | 'max_duration' | 'silence' | 'call_limit' | 'ice_failed' | 'timeout' | 'disconnected' | 'error';

export declare const CLOSE_REASONS: Record<number, EndReason>;

export interface CallEvents {
  connected: void;
  track: MediaStream;
  ended: { reason: EndReason; code?: number };
  error: Error;
  /** Live captions. A line is re-sent with more text while `final` is false; sent once more with final: true. */
  transcript: { role: 'user' | 'ai'; text: string; final: boolean };
  /** The server is recording this call. */
  recording: { active: boolean };
}

export declare class Call {
  readonly state: 'connecting' | 'connected' | 'ended';
  readonly localStream: MediaStream;
  readonly remoteStream: MediaStream | null;
  readonly muted: boolean;
  /** Resolves when the call ends. */
  readonly ended: Promise<CallEvents['ended']>;
  /** Returns an unsubscribe function. */
  on<K extends keyof CallEvents>(event: K, fn: (data: CallEvents[K]) => void): () => void;
  /** Mute/unmute the mic; toggles with no argument. Returns the new muted state. */
  mute(muted?: boolean): boolean;
  hangup(): void;
}

export interface ConnectOptions {
  /** session.ice_servers from your backend */
  iceServers?: RTCIceServer[];
  /** Use your own microphone stream instead of requesting one. */
  stream?: MediaStream;
  timeoutMs?: number;
  /** session.token, sent in the first message instead of the URL (needs Voxwire >= 0.4). */
  token?: string;
}

/** Start a call; resolves once media is flowing. */
export declare function connect(signalingUrl: string, opts?: ConnectOptions): Promise<Call>;

// ---- Rooms ----

export declare const PROTOCOL: 1;

export type RoomEndReason =
  | 'left' | 'server_error' | 'room_ended' | 'replaced' | 'unsupported_protocol' | 'invalid_token'
  | 'removed' | 'unknown_room' | 'room_full' | 'server_full' | 'timeout' | 'ice_failed' | 'disconnected';

export declare const ROOM_CLOSE_REASONS: Record<number, RoomEndReason>;

export type TrackSource = 'microphone' | 'camera' | 'screen' | 'agent';
export type VideoQuality = 'high' | 'medium' | 'low' | 'off';
export type ConnectionQuality = 'excellent' | 'good' | 'poor' | 'lost';

export interface RemoteTrack {
  identity: string;
  track: MediaStreamTrack;
  kind: 'audio' | 'video';
  source: TrackSource;
  trackSid: string;
}

export interface RemoteParticipant {
  identity: string;
  name: string;
  metadata: Record<string, unknown>;
  isAgent: boolean;
  isModerator: boolean;
  muted: boolean;
  mutedByModerator: boolean;
  audioTrack: MediaStreamTrack | null;
  videoTrack: MediaStreamTrack | null;
  screenTrack: MediaStreamTrack | null;
  tracks: Map<string, RemoteTrack>;
}

export interface LocalMediaFailure {
  reason: 'mic_denied' | 'camera_denied' | 'no_device' | 'device_error';
  error: unknown;
}

export interface Vector3 { x: number; y: number; z?: number }

export interface RoomEvents {
  participant_joined: RemoteParticipant;
  participant_left: { identity: string };
  /** One MediaStreamTrack per speaker, labelled with who it is. A new listener first gets the tracks already here. */
  track: RemoteTrack;
  track_unpublished: { identity: string; trackSid: string; kind: 'audio' | 'video'; source: TrackSource };
  muted: { identity: string; by: string };
  unmuted: { identity: string; by: string };
  /** Loudest first. */
  active_speakers: string[];
  connection_quality: Record<string, ConnectionQuality>;
  /** Captions from the room's AI agent; `identity` names who spoke. */
  transcript: { role: 'user' | 'ai'; identity?: string; text: string; final: boolean };
  reconnecting: { reason: string };
  reconnected: {};
  disconnected: { reason: RoomEndReason; code?: number };
  removed: {};
  room_ended: {};
  /** Your microphone could not be used; you are in the room as a listener. Replayed to late listeners. */
  local_audio_failed: LocalMediaFailure;
  local_video_failed: LocalMediaFailure;
  error: Error;
}

export declare class Room {
  readonly state: 'connecting' | 'connected' | 'reconnecting' | 'disconnected';
  readonly identity: string;
  readonly roomId: string;
  readonly participants: Map<string, RemoteParticipant>;
  readonly localStream: MediaStream | null;
  readonly cameraTrack: MediaStreamTrack | null;
  readonly screenTrack: MediaStreamTrack | null;
  readonly muted: boolean;
  readonly mutedByModerator: boolean;
  /** Set when the microphone could not be used. */
  readonly localAudioError: LocalMediaFailure | null;
  /** Remote tracks dropped because they arrived on a mid no server offer named (each also logs a console warning). Should stay 0. */
  readonly droppedTracks: number;
  on<K extends keyof RoomEvents>(event: K, fn: (data: RoomEvents[K]) => void): () => void;
  /** Toggles with no argument. Returns the new muted state. */
  mute(muted?: boolean): boolean;
  enableCamera(on?: boolean): Promise<void>;
  shareScreen(on?: boolean): Promise<void>;
  /** What you receive for one video track; 'off' pauses it. */
  setVideoQuality(trackSid: string, quality: VideoQuality): void;
  /** Push-to-talk to the room's AI agent. */
  talkToAgent(active: boolean): void;
  /** Moderators only. */
  muteParticipant(identity: string, muted?: boolean): void;
  removeParticipant(identity: string): void;
  /** 0..1. Needs playAudio. */
  setVolume(identity: string, volume: number): void;
  /** Spatial audio (HRTF panner). Needs playAudio. */
  setPosition(identity: string, position: Vector3): void;
  setListenerPosition(position: Vector3, forward?: Vector3, up?: Vector3): void;
  leave(): void;
}

export interface JoinRoomOptions {
  /** The room pass from your backend (POST /api/room/{id}/token). */
  token?: string;
  /** Fetches a fresh pass for every join and rejoin; use instead of token so reconnecting works after it expires. */
  getToken?: () => Promise<string>;
  /** Play everyone's audio through Web Audio, enabling setVolume and setPosition. Default false. */
  playAudio?: boolean;
  /** PannerNode settings for setPosition, e.g. { refDistance: 50, rolloffFactor: 1 }. */
  panner?: Partial<PannerOptions>;
  iceServers?: RTCIceServer[];
  /** Publish your microphone when the pass allows it. Default true. */
  audio?: boolean;
  /** Publish your camera. Default false. */
  video?: boolean;
  videoConstraints?: MediaTrackConstraints;
  stream?: MediaStream;
  /** Send three camera qualities. Default true. */
  simulcast?: boolean;
  defaultVideoQuality?: Exclude<VideoQuality, 'off'>;
  /** Rejoin after a network drop. Default true. */
  reconnect?: boolean;
  reconnectAttempts?: number;
  /** Tries for the first join when the failure is temporary (network, server error, getToken). Default 3. */
  joinAttempts?: number;
  /** For the whole join, retries included. Default 15000. */
  timeoutMs?: number;
}

/** What joinRoom() rejects with. */
export interface JoinRoomError extends Error {
  /** WebSocket close code, when the server closed the connection. */
  code?: number;
  /** e.g. 'invalid_token', 'room_full', 'unknown_room', 'token_error' (getToken threw), 'server_error', 'timeout'. */
  reason: string;
  /** True when trying again later can work. */
  retryable: boolean;
}

/** Join a room; resolves once you are in. Rejects with a JoinRoomError. */
export declare function joinRoom(signalingUrl: string, opts: JoinRoomOptions): Promise<Room>;

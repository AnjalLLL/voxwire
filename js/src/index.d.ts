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
}

/** Start a call; resolves once media is flowing. */
export declare function connect(signalingUrl: string, opts?: ConnectOptions): Promise<Call>;

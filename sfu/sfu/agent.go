package sfu

import (
	"fmt"
	"sync"
	"time"

	"github.com/AnjalLLL/voxwire/sfu/audio"
	"github.com/pion/rtp"
)

// Agent is the AI inside a room. It decodes and mixes the participants it listens to into one 16 kHz
// stream for the AI (the same gRPC path a one-to-one call uses), and its reply is a normal room track.
type Agent struct {
	room      *Room
	Identity  string
	session   *Session
	listenAll bool // false = push-to-talk: only participants holding the talk button are heard

	mu        sync.Mutex
	listening map[string]bool
	decoders  map[string]*audio.RTPCodec
	bufs      map[string][]byte // 48 kHz mono PCM waiting to be mixed
}

const maxAgentBuf = 48000 * 2 / 5 // 200 ms per participant; older audio is dropped

// AddAgent puts the session's AI in the room. The agent leaves when the session closes.
func (r *Room) AddAgent(s *Session, identity string, listenAll bool) error {
	a := &Agent{room: r, Identity: identity, session: s, listenAll: listenAll,
		listening: map[string]bool{}, decoders: map[string]*audio.RTPCodec{}, bufs: map[string][]byte{}}
	r.mu.Lock()
	if r.closed {
		r.mu.Unlock()
		return fmt.Errorf("room %s is closed", r.ID)
	}
	if !r.agent.CompareAndSwap(nil, a) {
		r.mu.Unlock()
		return fmt.Errorf("room %s already has an agent", r.ID)
	}
	t := &PubTrack{Sid: newSid(), Owner: identity, Kind: "audio", Source: "agent", key: identity + "/agent"}
	r.mu.Unlock()
	local, err := s.StartPlayback(t.Sid, identity)
	if err != nil {
		r.agent.Store(nil)
		return err
	}
	t.audioLocal = local
	r.mu.Lock()
	r.tracks[t.Sid] = t
	r.byKey[t.key] = t
	r.mu.Unlock()
	r.publish(t)

	go a.mixLoop()
	go func() {
		<-s.Done()
		r.unpublish(t)
		r.agent.CompareAndSwap(a, nil)
		r.closeIfEmpty()
	}()
	return nil
}

func (r *Room) Agent() *Agent { return r.agent.Load() }

// SetListening is push-to-talk: while active, the agent hears this participant.
func (a *Agent) SetListening(identity string, active bool) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if active {
		a.listening[identity] = true
	} else {
		delete(a.listening, identity)
	}
}

func (a *Agent) forget(identity string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	delete(a.listening, identity)
	delete(a.decoders, identity)
	delete(a.bufs, identity)
}

func (a *Agent) feed(identity string, opus []byte) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if !a.listenAll && !a.listening[identity] {
		return
	}
	d := a.decoders[identity]
	if d == nil {
		d = audio.NewRTPCodec()
		a.decoders[identity] = d
	}
	pcm, err := d.Decode(&rtp.Packet{Payload: opus})
	if err != nil {
		return
	}
	b := append(a.bufs[identity], pcm...)
	if len(b) > maxAgentBuf {
		b = b[len(b)-maxAgentBuf:]
	}
	a.bufs[identity] = b
}

// mixLoop sums 20 ms from everyone every 20 ms. It sends silence when nobody talks,
// so the AI's voice activity detection sees the end of a turn.
func (a *Agent) mixLoop() {
	tick := time.NewTicker(audio.OpusFrameDuration)
	defer tick.Stop()
	down, _ := audio.NewResampler(48000, 16000)
	for {
		select {
		case <-a.session.Done():
			return
		case <-tick.C:
		}
		a.session.PushUserAudio(down.Resample(a.mix()))
	}
}

func (a *Agent) mix() []byte {
	const n = frameBytes48k / 2
	sum := make([]int32, n)
	a.mu.Lock()
	for id, b := range a.bufs {
		k := min(len(b)/2, n)
		for i := 0; i < k; i++ {
			sum[i] += int32(int16(uint16(b[2*i]) | uint16(b[2*i+1])<<8))
		}
		a.bufs[id] = b[2*k:]
	}
	a.mu.Unlock()
	out := make([]byte, 2*n)
	for i, v := range sum {
		v = max(-32768, min(32767, v))
		out[2*i], out[2*i+1] = byte(v), byte(uint16(v)>>8)
	}
	return out
}

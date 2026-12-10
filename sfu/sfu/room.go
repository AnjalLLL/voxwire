package sfu

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"log"
	"sort"
	"sync"
	"sync/atomic"
	"time"

	"github.com/pion/rtp"
	"github.com/pion/sdp/v3"
	"github.com/pion/webrtc/v4"
)

// Msg is one signaling message, sent to the browser as JSON through the Python server.
type Msg = map[string]any

// Room forwards every publisher's RTP to every other participant without decoding it.
// Each participant has two peer connections: "pub" (the browser offers, we answer) and
// "sub" (we offer, the browser answers). Only one side ever offers on each, so there is no glare.
type Room struct {
	ID      string
	mu      sync.Mutex
	peers   map[string]*Peer
	tracks  map[string]*PubTrack // by track sid
	byKey   map[string]*PubTrack // by identity/mid, to group simulcast layers
	agent   atomic.Pointer[Agent]
	done    chan struct{}
	onEmpty func(*Room)
	closed  bool

	speakers []string          // monitor goroutine only
	quality  map[string]string // monitor goroutine only
}

func NewRoom(id string, onEmpty func(*Room)) *Room {
	r := &Room{ID: id, peers: map[string]*Peer{}, tracks: map[string]*PubTrack{}, byKey: map[string]*PubTrack{},
		done: make(chan struct{}), onEmpty: onEmpty, quality: map[string]string{}}
	go r.monitor()
	return r
}

func newSid() string {
	b := make([]byte, 6)
	rand.Read(b)
	return "TR_" + hex.EncodeToString(b)
}

// Join adds a participant. A second join with the same identity replaces the first connection.
func (r *Room) Join(identity string, canPublish, canSubscribe, muted bool) (*Peer, error) {
	pub, err := newPeerConnection()
	if err != nil {
		return nil, err
	}
	sub, err := newPeerConnection()
	if err != nil {
		pub.Close()
		return nil, err
	}
	p := &Peer{room: r, Identity: identity, CanPublish: canPublish, CanSubscribe: canSubscribe, pub: pub, sub: sub,
		out: make(chan []byte, 1024), done: make(chan struct{}), sources: map[string]string{},
		senders: map[string]*webrtc.RTPSender{}, downs: map[string]*downTrack{}}
	p.serverMuted.Store(muted)

	r.mu.Lock()
	if r.closed {
		r.mu.Unlock()
		pub.Close()
		sub.Close()
		return nil, fmt.Errorf("room %s is closed", r.ID)
	}
	old := r.peers[identity]
	r.peers[identity] = p
	var existing []*PubTrack
	for _, t := range r.tracks {
		existing = append(existing, t)
	}
	r.mu.Unlock()
	if old != nil {
		old.Close()
	}

	for target, pc := range map[string]*webrtc.PeerConnection{"pub": pub, "sub": sub} {
		target := target
		pc.OnICECandidate(func(c *webrtc.ICECandidate) {
			if c != nil {
				p.send(Msg{"type": "ice-candidate", "target": target, "candidate": c.ToJSON()})
			}
		})
		pc := pc
		pc.OnICEConnectionStateChange(func(s webrtc.ICEConnectionState) {
			m := Msg{"type": "media_state", "target": target, "ice": s.String()}
			if s == webrtc.ICEConnectionStateConnected {
				if cp, err := pc.SCTP().Transport().ICETransport().GetSelectedCandidatePair(); err == nil && cp != nil {
					m["candidate_pair"] = cp.String()
				}
			}
			pair, _ := m["candidate_pair"].(string)
			log.Printf("[room %s] %s %s ice %s %s", r.ID, identity, target, s, pair)
			p.send(m)
		})
		pc.OnConnectionStateChange(func(s webrtc.PeerConnectionState) {
			log.Printf("[room %s] %s %s connection %s", r.ID, identity, target, s)
			p.send(Msg{"type": "media_state", "target": target, "connection": s.String()})
			if s == webrtc.PeerConnectionStateFailed {
				p.Close()
			}
		})
	}
	pub.OnTrack(p.onTrack)

	for _, t := range existing {
		p.send(t.info("track_published"))
	}
	if p.subscribeAll(existing) {
		p.negotiate()
	}
	return p, nil
}

func (r *Room) snapshot() []*Peer {
	r.mu.Lock()
	defer r.mu.Unlock()
	out := make([]*Peer, 0, len(r.peers))
	for _, p := range r.peers {
		out = append(out, p)
	}
	return out
}

func (r *Room) broadcast(m Msg) {
	for _, p := range r.snapshot() {
		p.send(m)
	}
}

func (r *Room) trackInfo(sid string) Msg {
	r.mu.Lock()
	t := r.tracks[sid]
	r.mu.Unlock()
	if t == nil {
		return nil
	}
	return Msg{"track_sid": t.Sid, "identity": t.Owner, "kind": t.Kind, "source": t.Source}
}

// publish announces a new track and adds it to every subscriber.
func (r *Room) publish(t *PubTrack) {
	r.broadcast(t.info("track_published"))
	for _, p := range r.snapshot() {
		if p.subscribeAll([]*PubTrack{t}) {
			p.negotiate()
		}
	}
}

func (r *Room) unpublish(t *PubTrack) {
	r.mu.Lock()
	if r.tracks[t.Sid] != t {
		r.mu.Unlock()
		return
	}
	delete(r.tracks, t.Sid)
	delete(r.byKey, t.key)
	r.mu.Unlock()
	for _, p := range r.snapshot() {
		if p.unsubscribe(t) {
			p.negotiate()
		}
	}
	r.broadcast(t.info("track_unpublished"))
}

func (r *Room) removePeer(p *Peer) {
	r.mu.Lock()
	if r.peers[p.Identity] == p {
		delete(r.peers, p.Identity)
	}
	var owned []*PubTrack
	for _, t := range r.tracks {
		if t.owner == p {
			owned = append(owned, t)
		}
	}
	r.mu.Unlock()
	for _, t := range owned {
		r.unpublish(t)
	}
	for _, t := range r.allTracks() {
		t.removeDown(p.Identity)
	}
	if a := r.agent.Load(); a != nil {
		a.forget(p.Identity)
	}
	r.closeIfEmpty()
}

func (r *Room) allTracks() []*PubTrack {
	r.mu.Lock()
	defer r.mu.Unlock()
	out := make([]*PubTrack, 0, len(r.tracks))
	for _, t := range r.tracks {
		out = append(out, t)
	}
	return out
}

func (r *Room) closeIfEmpty() {
	r.mu.Lock()
	empty := len(r.peers) == 0 && r.agent.Load() == nil && !r.closed
	if empty {
		r.closed = true
		close(r.done)
	}
	r.mu.Unlock()
	if empty && r.onEmpty != nil {
		r.onEmpty(r)
	}
}

// SetServerMuted is the moderator mute: the SFU stops forwarding the participant's audio.
func (r *Room) SetServerMuted(identity string, muted bool) bool {
	r.mu.Lock()
	p := r.peers[identity]
	r.mu.Unlock()
	if p != nil {
		p.serverMuted.Store(muted)
	}
	return p != nil
}

func (r *Room) PeerCount() int {
	r.mu.Lock()
	defer r.mu.Unlock()
	return len(r.peers)
}

// monitor sends active speakers (from the RTP audio-level extension) and connection quality.
func (r *Room) monitor() {
	speak := time.NewTicker(300 * time.Millisecond)
	qual := time.NewTicker(3 * time.Second)
	defer speak.Stop()
	defer qual.Stop()
	for {
		select {
		case <-r.done:
			return
		case <-speak.C:
			if s := r.activeSpeakers(); !equal(s, r.speakers) {
				r.speakers = s
				r.broadcast(Msg{"type": "active_speakers", "identities": s})
			}
		case <-qual.C:
			q := map[string]string{}
			changed := false
			for _, p := range r.snapshot() {
				q[p.Identity] = p.connectionQuality()
				changed = changed || q[p.Identity] != r.quality[p.Identity]
			}
			if changed || len(q) != len(r.quality) {
				r.quality = q
				r.broadcast(Msg{"type": "connection_quality", "qualities": q})
			}
		}
	}
}

func (r *Room) activeSpeakers() []string {
	now := time.Now()
	type lv struct {
		id    string
		level uint8
	}
	var loud []lv
	for _, t := range r.allTracks() {
		if t.Kind != "audio" {
			continue
		}
		until, level := t.loudness()
		if until.After(now) && (t.owner == nil || !t.owner.serverMuted.Load()) {
			loud = append(loud, lv{t.Owner, level})
		}
	}
	sort.Slice(loud, func(i, j int) bool { return loud[i].level < loud[j].level }) // lower dBov = louder
	ids := []string{}
	for _, l := range loud {
		ids = append(ids, l.id)
	}
	return ids
}

func equal(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// Stats sums RTP stats over every peer connection in the room, for /metrics.
type Stats struct {
	PacketsReceived, PacketsLost, BytesReceived, BytesSent uint64
	JitterSum                                              float64
	JitterCount                                            int
}

func (r *Room) AddStats(s *Stats) {
	for _, p := range r.snapshot() {
		for _, pc := range []*webrtc.PeerConnection{p.pub, p.sub} {
			for _, st := range pc.GetStats() {
				switch v := st.(type) {
				case webrtc.InboundRTPStreamStats:
					s.PacketsReceived += uint64(v.PacketsReceived)
					if v.PacketsLost > 0 {
						s.PacketsLost += uint64(v.PacketsLost)
					}
					s.BytesReceived += v.BytesReceived
					s.JitterSum += v.Jitter
					s.JitterCount++
				case webrtc.OutboundRTPStreamStats:
					s.BytesSent += v.BytesSent
				}
			}
		}
	}
}

// Peer is one participant: two peer connections and the signaling queue to its browser.
type Peer struct {
	room                     *Room
	Identity                 string
	CanPublish, CanSubscribe bool
	pub, sub                 *webrtc.PeerConnection
	out                      chan []byte
	done                     chan struct{}
	closeOnce                sync.Once
	serverMuted              atomic.Bool

	mu      sync.Mutex
	sources map[string]string            // pub mid -> camera / screen / microphone, from the browser's offer
	senders map[string]*webrtc.RTPSender // track sid -> sender on sub
	downs   map[string]*downTrack        // video track sid -> this subscriber's layer selector

	early map[string][]webrtc.ICECandidateInit // candidates that arrived before the description; Handle's goroutine only

	negMu       sync.Mutex
	negotiating bool
	pendingNeg  bool

	lastRecv, lastLost int64 // monitor goroutine only
}

func (p *Peer) Out() <-chan []byte            { return p.out }
func (p *Peer) Done() <-chan struct{}         { return p.done }
func (p *Peer) ServerMuted() bool             { return p.serverMuted.Load() }
func (p *Peer) SubPC() *webrtc.PeerConnection { return p.sub }

// Send queues a message for the browser.
func (p *Peer) Send(m Msg) { p.send(m) }

func (p *Peer) send(m Msg) {
	b, err := json.Marshal(m)
	if err != nil {
		return
	}
	select {
	case p.out <- b:
	case <-p.done:
	default: // the browser isn't reading: drop it rather than stall the room
		log.Printf("[room %s] %s signaling queue full, disconnecting", p.room.ID, p.Identity)
		go p.Close()
	}
}

func (p *Peer) Close() {
	p.closeOnce.Do(func() {
		close(p.done)
		p.pub.Close()
		p.sub.Close()
		p.room.removePeer(p)
	})
}

type inMsg struct {
	Type      string                   `json:"type"`
	Target    string                   `json:"target"`
	SDP       string                   `json:"sdp"`
	Candidate *webrtc.ICECandidateInit `json:"candidate"`
	Sources   map[string]string        `json:"sources"`
	TrackSid  string                   `json:"track_sid"`
	Quality   string                   `json:"quality"`
}

// Handle processes one message from the browser. Messages are handled in order.
func (p *Peer) Handle(raw []byte) error {
	var m inMsg
	if err := json.Unmarshal(raw, &m); err != nil {
		return err
	}
	switch m.Type {
	case "offer": // the browser (re)negotiates what it publishes
		p.mu.Lock()
		for mid, src := range m.Sources {
			p.sources[mid] = src
		}
		p.mu.Unlock()
		if err := p.pub.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: m.SDP}); err != nil {
			return err
		}
		p.flushEarly("pub")
		answer, err := p.pub.CreateAnswer(nil)
		if err != nil {
			return err
		}
		if err := p.pub.SetLocalDescription(answer); err != nil {
			return err
		}
		p.send(Msg{"type": "answer", "target": "pub", "sdp": answer.SDP})
	case "answer":
		if err := p.sub.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: m.SDP}); err != nil {
			return err
		}
		p.flushEarly("sub")
		p.negMu.Lock()
		p.negotiating = false
		again := p.pendingNeg
		p.pendingNeg = false
		p.negMu.Unlock()
		if again {
			p.negotiate()
		}
	case "ice-candidate":
		if m.Candidate == nil {
			return nil
		}
		pc := p.pc(m.Target)
		if pc.RemoteDescription() == nil {
			if p.early == nil {
				p.early = map[string][]webrtc.ICECandidateInit{}
			}
			p.early[m.Target] = append(p.early[m.Target], *m.Candidate)
			return nil
		}
		return pc.AddICECandidate(*m.Candidate)
	case "set_quality":
		p.mu.Lock()
		d := p.downs[m.TrackSid]
		p.mu.Unlock()
		if d == nil {
			return fmt.Errorf("no video track %q", m.TrackSid)
		}
		d.setQuality(m.Quality)
	}
	return nil
}

func (p *Peer) pc(target string) *webrtc.PeerConnection {
	if target == "sub" {
		return p.sub
	}
	return p.pub
}

func (p *Peer) flushEarly(target string) {
	for _, c := range p.early[target] {
		p.pc(target).AddICECandidate(c)
	}
	delete(p.early, target)
}

// negotiate sends a new offer on the sub connection. Changes made while an offer is out are batched into the next one.
func (p *Peer) negotiate() {
	p.negMu.Lock()
	if p.negotiating {
		p.pendingNeg = true
		p.negMu.Unlock()
		return
	}
	p.negotiating = true
	p.negMu.Unlock()

	fail := func(err error) {
		log.Printf("[room %s] negotiate with %s: %v", p.room.ID, p.Identity, err)
		p.negMu.Lock()
		p.negotiating = false
		p.negMu.Unlock()
	}
	offer, err := p.sub.CreateOffer(nil)
	if err != nil {
		fail(err)
		return
	}
	if err = p.sub.SetLocalDescription(offer); err != nil {
		fail(err)
		return
	}
	tracks := Msg{}
	for _, t := range p.sub.GetTransceivers() {
		if s := t.Sender(); s != nil && s.Track() != nil {
			if info := p.room.trackInfo(s.Track().ID()); info != nil {
				tracks[t.Mid()] = info
			}
		}
	}
	p.send(Msg{"type": "offer", "target": "sub", "sdp": offer.SDP, "tracks": tracks})
}

// subscribeAll adds tracks to this participant's sub connection. Returns whether anything was added.
func (p *Peer) subscribeAll(ts []*PubTrack) bool {
	added := false
	for _, t := range ts {
		if !p.CanSubscribe || t.Owner == p.Identity {
			continue
		}
		p.mu.Lock()
		_, dup := p.senders[t.Sid]
		p.mu.Unlock()
		if dup {
			continue
		}
		local := t.audioLocal
		var d *downTrack
		if t.Kind == "video" {
			var err error
			if d, err = newDownTrack(t); err != nil {
				log.Printf("[room %s] video track for %s: %v", p.room.ID, p.Identity, err)
				continue
			}
			local = d.local
		}
		sender, err := p.sub.AddTrack(local)
		if err != nil {
			log.Printf("[room %s] add track for %s: %v", p.room.ID, p.Identity, err)
			continue
		}
		p.mu.Lock()
		p.senders[t.Sid] = sender
		if d != nil {
			p.downs[t.Sid] = d
		}
		p.mu.Unlock()
		if d != nil {
			t.addDown(p.Identity, d)
		}
		go readRTCP(sender, d)
		added = true
	}
	return added
}

func (p *Peer) unsubscribe(t *PubTrack) bool {
	p.mu.Lock()
	sender := p.senders[t.Sid]
	delete(p.senders, t.Sid)
	delete(p.downs, t.Sid)
	p.mu.Unlock()
	t.removeDown(p.Identity)
	if sender == nil {
		return false
	}
	if err := p.sub.RemoveTrack(sender); err != nil {
		return false // connection closed
	}
	return true
}

// readRTCP drains RTCP (the interceptors need it read) and passes keyframe requests to the publisher.
func readRTCP(s *webrtc.RTPSender, d *downTrack) {
	for {
		pkts, _, err := s.ReadRTCP()
		if err != nil {
			return
		}
		if d != nil && wantsKeyframe(pkts) {
			d.requestKeyframe()
		}
	}
}

func (p *Peer) onTrack(remote *webrtc.TrackRemote, recv *webrtc.RTPReceiver) {
	if !p.CanPublish { // the browser can send, but nobody will ever receive it
		for {
			if _, _, err := remote.ReadRTP(); err != nil {
				return
			}
		}
	}
	mid := ""
	for _, tr := range p.pub.GetTransceivers() {
		if tr.Receiver() == recv {
			mid = tr.Mid()
		}
	}
	kind := remote.Kind().String()
	p.mu.Lock()
	source := p.sources[mid]
	p.mu.Unlock()
	if source == "" {
		source = map[string]string{"audio": "microphone", "video": "camera"}[kind]
	}

	r := p.room
	key := p.Identity + "/" + mid
	r.mu.Lock()
	t := r.byKey[key]
	isNew := t == nil
	if isNew {
		t = &PubTrack{Sid: newSid(), Owner: p.Identity, Kind: kind, Source: source, key: key, owner: p,
			codec: remote.Codec().RTPCodecCapability, layers: map[string]*webrtc.TrackRemote{},
			downs: map[string]*downTrack{}, ssrcs: map[string]uint32{}, lastPLI: map[string]time.Time{}}
		if kind == "audio" {
			local, err := webrtc.NewTrackLocalStaticRTP(t.codec, t.Sid, p.Identity)
			if err != nil {
				r.mu.Unlock()
				log.Printf("[room %s] local track: %v", r.ID, err)
				return
			}
			t.audioLocal = local
		}
		r.tracks[t.Sid] = t
		r.byKey[key] = t
	}
	r.mu.Unlock()
	log.Printf("[room %s] %s publishes %s %s (rid %q)", r.ID, p.Identity, kind, source, remote.RID())

	if kind == "audio" {
		if isNew {
			r.publish(t)
		}
		p.forwardAudio(t, remote, recv)
		r.unpublish(t)
		return
	}
	t.addLayer(remote)
	if isNew {
		r.publish(t)
	} else {
		t.refreshDowns()
	}
	t.forwardVideo(remote)
	if t.removeLayer(remote.RID()) == 0 {
		r.unpublish(t)
	}
}

func (p *Peer) forwardAudio(t *PubTrack, remote *webrtc.TrackRemote, recv *webrtc.RTPReceiver) {
	levelID := 0
	for _, e := range recv.GetParameters().HeaderExtensions {
		if e.URI == sdp.AudioLevelURI {
			levelID = e.ID
		}
	}
	local := t.audioLocal.(*webrtc.TrackLocalStaticRTP)
	for {
		pkt, _, err := remote.ReadRTP()
		if err != nil {
			return
		}
		if levelID != 0 {
			if b := pkt.GetExtension(uint8(levelID)); b != nil {
				var l rtp.AudioLevelExtension
				if l.Unmarshal(b) == nil {
					t.noteLevel(l.Level)
				}
			}
		}
		if p.serverMuted.Load() {
			continue
		}
		if a := p.room.agent.Load(); a != nil {
			a.feed(p.Identity, pkt.Payload)
		}
		stripExtensions(pkt)
		local.WriteRTP(pkt)
	}
}

// Subscribers negotiate their own extension IDs, so the publisher's would be misread.
func stripExtensions(pkt *rtp.Packet) {
	pkt.Header.Extension = false
	pkt.Header.Extensions = nil
	pkt.Header.ExtensionProfile = 0
}

// connectionQuality grades the participant's upstream by packet loss since the last check.
func (p *Peer) connectionQuality() string {
	if s := p.pub.ConnectionState(); s == webrtc.PeerConnectionStateDisconnected || s == webrtc.PeerConnectionStateFailed {
		return "lost"
	}
	var recv, lost int64
	for _, st := range p.pub.GetStats() {
		if v, ok := st.(webrtc.InboundRTPStreamStats); ok {
			recv += int64(v.PacketsReceived)
			lost += int64(v.PacketsLost)
		}
	}
	dr, dl := recv-p.lastRecv, lost-p.lastLost
	p.lastRecv, p.lastLost = recv, lost
	if dr+dl <= 0 {
		return "excellent"
	}
	switch loss := float64(dl) / float64(dr+dl); {
	case loss < 0.02:
		return "excellent"
	case loss < 0.08:
		return "good"
	default:
		return "poor"
	}
}

// PubTrack is one published track. Audio fans out through one shared local track;
// video gets one downTrack per subscriber so each can pick its own simulcast layer.
type PubTrack struct {
	Sid, Owner, Kind, Source string
	key                      string
	owner                    *Peer // nil for the AI agent
	codec                    webrtc.RTPCodecCapability
	audioLocal               webrtc.TrackLocal

	mu     sync.RWMutex
	layers map[string]*webrtc.TrackRemote // rid -> layer ("" without simulcast)
	avail  []string                       // rids, lowest quality first
	downs  map[string]*downTrack          // subscriber identity ->

	pliMu   sync.Mutex
	ssrcs   map[string]uint32
	lastPLI map[string]time.Time

	levelMu   sync.Mutex
	loudUntil time.Time
	level     uint8
}

func (t *PubTrack) info(typ string) Msg {
	return Msg{"type": typ, "track_sid": t.Sid, "identity": t.Owner, "kind": t.Kind, "source": t.Source}
}

// noteLevel records RFC 6464 audio level: 0 is loudest, 127 silence.
func (t *PubTrack) noteLevel(level uint8) {
	if level > 50 {
		return
	}
	t.levelMu.Lock()
	t.loudUntil = time.Now().Add(600 * time.Millisecond)
	t.level = level
	t.levelMu.Unlock()
}

func (t *PubTrack) loudness() (time.Time, uint8) {
	t.levelMu.Lock()
	defer t.levelMu.Unlock()
	return t.loudUntil, t.level
}

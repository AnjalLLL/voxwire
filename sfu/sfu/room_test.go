package sfu

import (
	"encoding/json"
	"math"
	"sync"
	"testing"
	"time"

	"github.com/AnjalLLL/voxwire/sfu/audio"
	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
)

// testClient plays the browser: it answers the SFU's offers on "sub" and offers on "pub".
type testClient struct {
	t        *testing.T
	id       string
	peer     *Peer
	pub, sub *webrtc.PeerConnection
	tracks   chan *webrtc.TrackRemote
	events   chan Msg
	in       chan []byte

	mu      sync.Mutex
	pending map[string][]webrtc.ICECandidateInit
	subMids map[string]Msg
}

func join(t *testing.T, r *Room, id string, canPub, canSub bool) *testClient {
	t.Helper()
	peer, err := r.Join(id, canPub, canSub, false)
	if err != nil {
		t.Fatal(err)
	}
	c := &testClient{t: t, id: id, peer: peer, tracks: make(chan *webrtc.TrackRemote, 10), events: make(chan Msg, 100),
		in: make(chan []byte, 100), pending: map[string][]webrtc.ICECandidateInit{}, subMids: map[string]Msg{}}
	c.pub, _ = webrtc.NewPeerConnection(webrtc.Configuration{})
	c.sub, _ = webrtc.NewPeerConnection(webrtc.Configuration{})
	c.sub.OnTrack(func(tr *webrtc.TrackRemote, _ *webrtc.RTPReceiver) { c.tracks <- tr })
	for target, pc := range map[string]*webrtc.PeerConnection{"pub": c.pub, "sub": c.sub} {
		target := target
		pc.OnICECandidate(func(cand *webrtc.ICECandidate) {
			if cand != nil {
				c.toServer(Msg{"type": "ice-candidate", "target": target, "candidate": cand.ToJSON()})
			}
		})
	}
	go func() { // the Python relay calls Handle in order, from one goroutine
		for b := range c.in {
			if err := peer.Handle(b); err != nil {
				t.Logf("%s handle: %v", id, err)
			}
		}
	}()
	go c.loop()
	t.Cleanup(func() { peer.Close(); c.pub.Close(); c.sub.Close() })
	return c
}

func (c *testClient) toServer(m Msg) {
	b, _ := json.Marshal(m)
	select {
	case c.in <- b:
	case <-c.peer.Done():
	}
}

func (c *testClient) pc(target string) *webrtc.PeerConnection {
	if target == "sub" {
		return c.sub
	}
	return c.pub
}

func (c *testClient) flush(target string) {
	c.mu.Lock()
	cands := c.pending[target]
	delete(c.pending, target)
	c.mu.Unlock()
	for _, cand := range cands {
		c.pc(target).AddICECandidate(cand)
	}
}

func (c *testClient) loop() {
	for {
		select {
		case <-c.peer.Done():
			return
		case b := <-c.peer.Out():
			var m struct {
				Type, Target, SDP string
				Candidate         *webrtc.ICECandidateInit
				Tracks            map[string]Msg
			}
			json.Unmarshal(b, &m)
			switch m.Type {
			case "answer":
				c.pub.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: m.SDP})
				c.flush("pub")
			case "offer":
				c.mu.Lock()
				for mid, info := range m.Tracks {
					c.subMids[mid] = info
				}
				c.mu.Unlock()
				c.sub.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: m.SDP})
				c.flush("sub")
				ans, _ := c.sub.CreateAnswer(nil)
				c.sub.SetLocalDescription(ans)
				c.toServer(Msg{"type": "answer", "target": "sub", "sdp": ans.SDP})
			case "ice-candidate":
				if c.pc(m.Target).RemoteDescription() == nil { // trickle can beat the description; queue it
					c.mu.Lock()
					c.pending[m.Target] = append(c.pending[m.Target], *m.Candidate)
					c.mu.Unlock()
				} else {
					c.pc(m.Target).AddICECandidate(*m.Candidate)
				}
			default:
				var ev Msg
				json.Unmarshal(b, &ev)
				c.events <- ev
			}
		}
	}
}

// publishAudio adds a microphone track and sends a tone on it until the test ends.
func (c *testClient) publishAudio() {
	tr, _ := webrtc.NewTrackLocalStaticSample(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus}, "mic", c.id)
	if _, err := c.pub.AddTrack(tr); err != nil {
		c.t.Fatal(err)
	}
	offer, _ := c.pub.CreateOffer(nil)
	c.pub.SetLocalDescription(offer)
	c.toServer(Msg{"type": "offer", "target": "pub", "sdp": offer.SDP})
	stop := make(chan struct{})
	c.t.Cleanup(func() { close(stop) })
	go func() {
		codec := audio.NewRTPCodec()
		pcm := make([]byte, frameBytes48k)
		for i := 0; i < len(pcm)/2; i++ {
			v := int16(8000 * math.Sin(float64(i)*2*math.Pi*440/48000))
			pcm[2*i], pcm[2*i+1] = byte(v), byte(uint16(v)>>8)
		}
		tick := time.NewTicker(20 * time.Millisecond)
		defer tick.Stop()
		for {
			select {
			case <-stop:
				return
			case <-tick.C:
				opus, _ := codec.Encode(pcm)
				tr.WriteSample(media.Sample{Data: opus, Duration: 20 * time.Millisecond})
			}
		}
	}()
}

func (c *testClient) nextTrack(timeout time.Duration) *webrtc.TrackRemote {
	select {
	case tr := <-c.tracks:
		return tr
	case <-time.After(timeout):
		return nil
	}
}

func (c *testClient) waitEvent(typ string, timeout time.Duration) Msg {
	deadline := time.After(timeout)
	for {
		select {
		case ev := <-c.events:
			if ev["type"] == typ {
				return ev
			}
		case <-deadline:
			return nil
		}
	}
}

// receives reports whether RTP arrives on the track within the timeout.
func receives(tr *webrtc.TrackRemote, timeout time.Duration) bool {
	tr.SetReadDeadline(time.Now().Add(timeout))
	_, _, err := tr.ReadRTP()
	return err == nil
}

func TestRoomForwardsEachSpeakerAsItsOwnTrack(t *testing.T) {
	r := NewRoom("r1", nil)
	a := join(t, r, "alice", true, true)
	b := join(t, r, "bob", true, true)
	c := join(t, r, "carol", true, true)
	a.publishAudio()
	b.publishAudio()

	got := map[string]bool{}
	for i := 0; i < 2; i++ {
		tr := c.nextTrack(10 * time.Second)
		if tr == nil {
			t.Fatalf("carol got %d of 2 tracks", i)
		}
		got[tr.StreamID()] = true
		if !receives(tr, 5*time.Second) {
			t.Fatalf("no RTP on %s's track", tr.StreamID())
		}
	}
	if !got["alice"] || !got["bob"] {
		t.Fatalf("carol's tracks are labelled %v, want alice and bob", got)
	}
	if tr := a.nextTrack(10 * time.Second); tr == nil || tr.StreamID() != "bob" {
		t.Fatal("alice should receive only bob")
	}
	c.mu.Lock()
	identities := map[any]bool{}
	for _, info := range c.subMids {
		identities[info["identity"]] = true
	}
	c.mu.Unlock()
	if !identities["alice"] || !identities["bob"] {
		t.Fatalf("offer track map %v lacks identities", identities)
	}

	// A fourth person joins later and gets everyone without anyone reconnecting.
	d := join(t, r, "dave", true, true)
	for i := 0; i < 2; i++ {
		if tr := d.nextTrack(10 * time.Second); tr == nil || !receives(tr, 5*time.Second) {
			t.Fatalf("late joiner got %d of 2 working tracks", i)
		}
	}

	a.peer.Close()
	if ev := c.waitEvent("track_unpublished", 5*time.Second); ev == nil || ev["identity"] != "alice" {
		t.Fatalf("no track_unpublished for alice: %v", ev)
	}
}

func TestListenOnlyParticipantIsNeverForwarded(t *testing.T) {
	r := NewRoom("r2", nil)
	listener := join(t, r, "student", false, true)
	other := join(t, r, "teacher", true, true)
	listener.publishAudio() // the browser sends anyway
	other.publishAudio()
	if tr := listener.nextTrack(10 * time.Second); tr == nil || tr.StreamID() != "teacher" {
		t.Fatal("listener should still hear the teacher")
	}
	if tr := other.nextTrack(2 * time.Second); tr != nil {
		t.Fatalf("teacher received a track from %s", tr.StreamID())
	}
}

func TestServerMuteStopsForwarding(t *testing.T) {
	r := NewRoom("r3", nil)
	a := join(t, r, "a", true, true)
	b := join(t, r, "b", true, true)
	a.publishAudio()
	tr := b.nextTrack(10 * time.Second)
	if tr == nil || !receives(tr, 5*time.Second) {
		t.Fatal("no audio before mute")
	}
	r.SetServerMuted("a", true)
	time.Sleep(200 * time.Millisecond)
	for receives(tr, 100*time.Millisecond) { // drain what was in flight
	}
	if receives(tr, 500*time.Millisecond) {
		t.Fatal("audio still forwarded after server mute")
	}
	r.SetServerMuted("a", false)
	if !receives(tr, 2*time.Second) {
		t.Fatal("audio not forwarded after unmute")
	}
}

func TestSameIdentityReplacesTheOldConnection(t *testing.T) {
	r := NewRoom("r4", nil)
	first := join(t, r, "x", true, true)
	join(t, r, "x", true, true)
	select {
	case <-first.peer.Done():
	case <-time.After(time.Second):
		t.Fatal("first connection not closed")
	}
	if r.PeerCount() != 1 {
		t.Fatalf("want 1 peer, got %d", r.PeerCount())
	}
}

func TestRoomClosesWhenEmpty(t *testing.T) {
	closed := make(chan string, 1)
	r := NewRoom("r5", func(r *Room) { closed <- r.ID })
	p, _ := r.Join("solo", true, true, false)
	p.Close()
	select {
	case id := <-closed:
		if id != "r5" {
			t.Fatal(id)
		}
	case <-time.After(time.Second):
		t.Fatal("onEmpty not called")
	}
	if _, err := r.Join("late", true, true, false); err == nil {
		t.Fatal("joined a closed room")
	}
}

func TestAgentMixesOnlyWhoItListensTo(t *testing.T) {
	r := NewRoom("r6", nil)
	s := NewSession("agent-session")
	defer s.Close()
	if err := r.AddAgent(s, "tutor", false); err != nil {
		t.Fatal(err)
	}
	a := r.Agent()
	codec := audio.NewRTPCodec()
	pcm := make([]byte, frameBytes48k)
	for i := 0; i < len(pcm)/2; i++ {
		v := int16(8000 * math.Sin(float64(i)*2*math.Pi*300/48000))
		pcm[2*i], pcm[2*i+1] = byte(v), byte(uint16(v)>>8)
	}
	frame, _ := codec.Encode(pcm)
	loud := func() bool {
		for i := 0; i < 10; i++ {
			a.feed("kid", frame)
		}
		for i := 0; i < 15; i++ {
			chunk := <-s.GetAudioStream()
			for j := 0; j+1 < len(chunk); j += 2 {
				if v := int16(uint16(chunk[j]) | uint16(chunk[j+1])<<8); v > 1000 || v < -1000 {
					return true
				}
			}
		}
		return false
	}
	if loud() {
		t.Fatal("push-to-talk agent heard someone not holding the button")
	}
	a.SetListening("kid", true)
	if !loud() {
		t.Fatal("agent did not hear the participant holding the button")
	}
	if err := r.AddAgent(NewSession("second"), "tutor2", true); err == nil {
		t.Fatal("a room takes one agent")
	}
}

func TestDownTrackSwitchesLayersOnKeyframesOnly(t *testing.T) {
	pt := &PubTrack{Sid: "v", Owner: "o", codec: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeVP8}, ssrcs: map[string]uint32{}, lastPLI: map[string]time.Time{}}
	d, err := newDownTrack(pt)
	if err != nil {
		t.Fatal(err)
	}
	avail := []string{"q", "h", "f"}
	pkt := func(seq uint16, ts uint32) *rtp.Packet {
		return &rtp.Packet{Header: rtp.Header{SequenceNumber: seq, Timestamp: ts}}
	}
	d.write("f", pkt(100, 1000), false, avail)
	if d.started {
		t.Fatal("started without a keyframe")
	}
	d.write("q", pkt(5, 50), true, avail) // idle: any keyframe starts the video
	if d.current != "q" || d.lastSeq != 5 {
		t.Fatalf("idle track didn't start on the first keyframe: %q", d.current)
	}
	d.write("f", pkt(101, 1000), true, avail) // then moves to the wanted layer
	if d.lastSeq != 6 {
		t.Fatalf("seq not continuous across the switch: %d", d.lastSeq)
	}
	d.write("f", pkt(102, 4000), false, avail)
	if d.current != "f" || d.lastSeq != 7 {
		t.Fatalf("current %q lastSeq %d", d.current, d.lastSeq)
	}
	d.setQuality("low")
	d.write("f", pkt(103, 7000), false, avail) // keeps the old layer until the new one has a keyframe
	d.write("q", pkt(9, 70), false, avail)
	if d.current != "f" || d.lastSeq != 8 {
		t.Fatal("switched before a keyframe")
	}
	d.write("q", pkt(10, 80), true, avail)
	if d.current != "q" || d.lastSeq != 9 {
		t.Fatalf("after switch: %q seq %d, want q 9", d.current, d.lastSeq)
	}
	d.setQuality("off")
	d.write("q", pkt(11, 90), true, avail)
	if d.lastSeq != 9 {
		t.Fatal("paused track still forwarded")
	}
	if pick(1, []string{""}) != "" || pick(0, []string{"h", "f"}) != "h" || pick(2, avail) != "f" {
		t.Fatal("pick")
	}
}

func TestKeyframeDetection(t *testing.T) {
	cases := []struct {
		mime string
		p    []byte
		want bool
	}{
		{"video/VP8", []byte{0x10, 0x00}, true},                                // S=1, PID=0, P=0
		{"video/VP8", []byte{0x10, 0x01}, false},                               // P=1: interframe
		{"video/VP8", []byte{0x00, 0x00}, false},                               // not the start of a partition
		{"video/VP8", []byte{0x90, 0x80, 0x81, 0x02, 0x00}, true},              // X, two-byte PictureID
		{"video/H264", []byte{0x65}, true},                                     // IDR
		{"video/H264", []byte{0x41}, false},                                    // non-IDR slice
		{"video/H264", []byte{0x78, 0x00, 0x01, 0x67, 0x00, 0x01, 0x68}, true}, // STAP-A with SPS
		{"video/H264", []byte{0x7c, 0x85}, true},                               // FU-A start of IDR
		{"video/H264", []byte{0x7c, 0x05}, false},                              // FU-A middle
	}
	for i, c := range cases {
		if got := isKeyframe(c.mime, c.p); got != c.want {
			t.Errorf("case %d: got %v", i, got)
		}
	}
}

func TestVideoReachesALateJoiner(t *testing.T) {
	r := NewRoom("r7", nil)
	pub := join(t, r, "teacher", true, true)
	cam, _ := webrtc.NewTrackLocalStaticSample(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeVP8}, "cam", "teacher")
	pub.pub.AddTrack(cam)
	offer, _ := pub.pub.CreateOffer(nil)
	pub.pub.SetLocalDescription(offer)
	mid := pub.pub.GetTransceivers()[0].Mid()
	pub.toServer(Msg{"type": "offer", "target": "pub", "sdp": offer.SDP, "sources": map[string]string{mid: "screen"}})
	stop := make(chan struct{})
	defer close(stop)
	go func() {
		frame := 0
		for {
			select {
			case <-stop:
				return
			case <-time.After(33 * time.Millisecond):
			}
			b := make([]byte, 50)
			if frame%10 != 0 {
				b[0] = 0x01 // VP8 P bit: interframe; every 10th frame is a keyframe
			}
			cam.WriteSample(media.Sample{Data: b, Duration: 33 * time.Millisecond})
			frame++
		}
	}()
	time.Sleep(300 * time.Millisecond)
	viewer := join(t, r, "student", false, true)
	ev := viewer.waitEvent("track_published", 5*time.Second)
	if ev == nil || ev["kind"] != "video" || ev["source"] != "screen" {
		t.Fatalf("track_published = %v, want a screen video", ev)
	}
	tr := viewer.nextTrack(10 * time.Second)
	if tr == nil || tr.Kind() != webrtc.RTPCodecTypeVideo || !receives(tr, 3*time.Second) {
		t.Fatal("late joiner got no video within 3 s")
	}
	viewer.toServer(Msg{"type": "set_quality", "track_sid": ev["track_sid"], "quality": "off"})
	time.Sleep(300 * time.Millisecond)
	for receives(tr, 100*time.Millisecond) {
	}
	if receives(tr, 500*time.Millisecond) {
		t.Fatal("paused video still arrives")
	}
}

package sfu

import (
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/pion/rtcp"
	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
)

// Simulcast layer names. The JS SDK publishes q / h / f (quarter, half, full resolution).
func rank(rid string) int {
	switch rid {
	case "q", "l", "low":
		return 0
	case "h", "m", "mid", "medium":
		return 1
	}
	return 2 // "f", "high", or "" without simulcast
}

const noLayer = "\x00" // a downTrack forwarding nothing yet

var qualities = map[string]int{"off": -1, "low": 0, "medium": 1, "high": 2}

// pick returns the best layer at or below the wanted quality, else the lowest there is.
func pick(want int, avail []string) string {
	if len(avail) == 0 {
		return ""
	}
	best := avail[0]
	for _, rid := range avail {
		if rank(rid) <= want {
			best = rid
		}
	}
	return best
}

func (t *PubTrack) addLayer(remote *webrtc.TrackRemote) {
	rid := remote.RID()
	t.mu.Lock()
	t.layers[rid] = remote
	t.sortLayers()
	t.mu.Unlock()
	t.pliMu.Lock()
	t.ssrcs[rid] = uint32(remote.SSRC())
	t.pliMu.Unlock()
}

func (t *PubTrack) removeLayer(rid string) int {
	t.mu.Lock()
	defer t.mu.Unlock()
	delete(t.layers, rid)
	t.sortLayers()
	return len(t.layers)
}

func (t *PubTrack) sortLayers() {
	t.avail = t.avail[:0]
	for rid := range t.layers {
		t.avail = append(t.avail, rid)
	}
	sort.Slice(t.avail, func(i, j int) bool { return rank(t.avail[i]) < rank(t.avail[j]) })
}

func (t *PubTrack) addDown(identity string, d *downTrack) {
	t.mu.Lock()
	if t.downs != nil {
		t.downs[identity] = d
	}
	t.mu.Unlock()
	d.requestKeyframe()
}

func (t *PubTrack) removeDown(identity string) {
	t.mu.Lock()
	if t.downs != nil {
		delete(t.downs, identity)
	}
	t.mu.Unlock()
}

// refreshDowns asks for keyframes when a new layer appears, so waiting subscribers can switch to it.
func (t *PubTrack) refreshDowns() {
	t.mu.RLock()
	defer t.mu.RUnlock()
	for _, d := range t.downs {
		d.requestKeyframe()
	}
}

func (t *PubTrack) forwardVideo(remote *webrtc.TrackRemote) {
	rid := remote.RID()
	for {
		pkt, _, err := remote.ReadRTP()
		if err != nil {
			return
		}
		stripExtensions(pkt)
		key := isKeyframe(t.codec.MimeType, pkt.Payload)
		t.mu.RLock()
		for _, d := range t.downs {
			d.write(rid, pkt, key, t.avail)
		}
		t.mu.RUnlock()
	}
}

// requestKeyframe sends a PLI to the publisher for one layer, at most every 250 ms.
func (t *PubTrack) requestKeyframe(rid string) {
	if t.owner == nil {
		return
	}
	t.pliMu.Lock()
	ssrc, ok := t.ssrcs[rid]
	if !ok || time.Since(t.lastPLI[rid]) < 250*time.Millisecond {
		t.pliMu.Unlock()
		return
	}
	t.lastPLI[rid] = time.Now()
	t.pliMu.Unlock()
	t.owner.pub.WriteRTCP([]rtcp.Packet{&rtcp.PictureLossIndication{MediaSSRC: ssrc}})
}

// downTrack is one subscriber's view of a video track. It forwards one layer and only switches
// layers on a keyframe, rewriting sequence numbers and timestamps so the stream stays continuous.
type downTrack struct {
	t     *PubTrack
	local *webrtc.TrackLocalStaticRTP

	mu              sync.Mutex
	want            int    // -1 paused, 0 low, 1 medium, 2 high
	current, target string // layer being forwarded, layer wanted
	started         bool
	seqOff, lastSeq uint16
	tsOff, lastTs   uint32
}

func newDownTrack(t *PubTrack) (*downTrack, error) {
	local, err := webrtc.NewTrackLocalStaticRTP(t.codec, t.Sid, t.Owner)
	if err != nil {
		return nil, err
	}
	return &downTrack{t: t, local: local, want: 2, current: noLayer}, nil
}

func (d *downTrack) setQuality(q string) {
	want, ok := qualities[strings.ToLower(q)]
	if !ok {
		return
	}
	d.mu.Lock()
	changed := d.want != want
	d.want = want
	if want < 0 {
		d.current = noLayer // resuming must start on a keyframe
	}
	d.mu.Unlock()
	if changed && want >= 0 {
		d.t.mu.RLock()
		rid := pick(want, d.t.avail)
		d.t.mu.RUnlock()
		d.t.requestKeyframe(rid)
	}
}

func (d *downTrack) requestKeyframe() {
	d.mu.Lock()
	rid := d.target
	if d.current != noLayer && d.current == d.target {
		rid = d.current
	}
	d.mu.Unlock()
	d.t.requestKeyframe(rid)
}

func (d *downTrack) write(rid string, pkt *rtp.Packet, keyframe bool, avail []string) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.want < 0 {
		return
	}
	d.target = pick(d.want, avail)
	if rid != d.current {
		idle := d.current == noLayer
		if rid != d.target && !idle { // keep forwarding the current layer until the target has a keyframe
			return
		}
		if !keyframe {
			if rid == d.target {
				d.t.requestKeyframe(rid) // rate-limited; takes only pliMu
			}
			return
		}
		// Idle (just subscribed or resumed): start on the first keyframe from any layer, so video
		// appears even if the publisher isn't sending the wanted layer; move to it on its next keyframe.
		if d.started { // continue numbering from the last packet we sent
			d.seqOff = d.lastSeq + 1 - pkt.SequenceNumber
			d.tsOff = d.lastTs + 3000 - pkt.Timestamp // ~one frame at 90 kHz
		}
		d.current, d.started = rid, true
	}
	out := *pkt
	out.SequenceNumber += d.seqOff
	out.Timestamp += d.tsOff
	d.lastSeq, d.lastTs = out.SequenceNumber, out.Timestamp
	d.local.WriteRTP(&out)
}

func wantsKeyframe(pkts []rtcp.Packet) bool {
	for _, p := range pkts {
		switch p.(type) {
		case *rtcp.PictureLossIndication, *rtcp.FullIntraRequest:
			return true
		}
	}
	return false
}

// isKeyframe reports whether an RTP payload starts a keyframe (VP8 or H.264).
func isKeyframe(mime string, p []byte) bool {
	switch strings.ToLower(mime) {
	case "video/vp8":
		return isVP8Keyframe(p)
	case "video/h264":
		return isH264Keyframe(p)
	}
	return false
}

// RFC 7741 payload descriptor, then the VP8 frame header's P bit (0 = keyframe).
func isVP8Keyframe(p []byte) bool {
	if len(p) < 1 {
		return false
	}
	x, s, pid := p[0]&0x80 != 0, p[0]&0x10 != 0, p[0]&0x07
	if !s || pid != 0 {
		return false
	}
	i := 1
	if x {
		if len(p) < 2 {
			return false
		}
		ext := p[1]
		i = 2
		if ext&0x80 != 0 { // PictureID, 1 or 2 bytes
			if len(p) <= i {
				return false
			}
			if p[i]&0x80 != 0 {
				i += 2
			} else {
				i++
			}
		}
		if ext&0x40 != 0 { // TL0PICIDX
			i++
		}
		if ext&0x30 != 0 { // TID / KEYIDX
			i++
		}
	}
	return len(p) > i && p[i]&0x01 == 0
}

// RFC 6184: an IDR (5) or SPS (7) NAL, alone, in a STAP-A, or at the start of an FU-A.
func isH264Keyframe(p []byte) bool {
	if len(p) < 1 {
		return false
	}
	key := func(nal byte) bool { t := nal & 0x1f; return t == 5 || t == 7 }
	switch p[0] & 0x1f {
	case 24: // STAP-A
		for i := 1; i+2 < len(p); {
			size := int(p[i])<<8 | int(p[i+1])
			if key(p[i+2]) {
				return true
			}
			i += 2 + size
		}
		return false
	case 28: // FU-A
		return len(p) > 1 && p[1]&0x80 != 0 && key(p[1])
	}
	return key(p[0])
}

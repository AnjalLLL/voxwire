package sfu

import (
	"crypto/hmac"
	"crypto/sha1"
	"encoding/base64"
	"fmt"
	"log"
	"net"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/interceptor"
	"github.com/pion/sdp/v3"
	"github.com/pion/webrtc/v4"
)

var (
	apiOnce sync.Once
	api     *webrtc.API
	apiErr  error
)

// OpenMediaPorts opens the media UDP (and TCP) ports now instead of at the first connection,
// so a port problem shows at startup and the ports answer before anyone has joined.
func OpenMediaPorts() error {
	_, err := sharedAPI()
	return err
}

// sharedAPI is built once: every peer connection shares one UDP port (and optionally one TCP port),
// so the number of calls isn't capped by a port range. Pion copies the media engine per connection.
func sharedAPI() (*webrtc.API, error) {
	apiOnce.Do(func() { api, apiErr = newAPI() })
	return api, apiErr
}

func newAPI() (*webrtc.API, error) {
	m := &webrtc.MediaEngine{}
	fb := []webrtc.RTCPFeedback{{Type: "goog-remb"}, {Type: "ccm", Parameter: "fir"}, {Type: "nack"}, {Type: "nack", Parameter: "pli"}}
	codecs := []struct {
		kind webrtc.RTPCodecType
		p    webrtc.RTPCodecParameters
	}{
		{webrtc.RTPCodecTypeAudio, webrtc.RTPCodecParameters{RTPCodecCapability: webrtc.RTPCodecCapability{
			MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2, SDPFmtpLine: "minptime=10;useinbandfec=1"}, PayloadType: 111}},
		{webrtc.RTPCodecTypeVideo, webrtc.RTPCodecParameters{RTPCodecCapability: webrtc.RTPCodecCapability{
			MimeType: webrtc.MimeTypeVP8, ClockRate: 90000, RTCPFeedback: fb}, PayloadType: 96}},
		{webrtc.RTPCodecTypeVideo, webrtc.RTPCodecParameters{RTPCodecCapability: webrtc.RTPCodecCapability{
			MimeType: webrtc.MimeTypeH264, ClockRate: 90000, RTCPFeedback: fb,
			SDPFmtpLine: "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f"}, PayloadType: 102}},
	}
	for _, c := range codecs {
		if err := m.RegisterCodec(c.p, c.kind); err != nil {
			return nil, err
		}
	}
	if err := m.RegisterHeaderExtension(webrtc.RTPHeaderExtensionCapability{URI: sdp.AudioLevelURI}, webrtc.RTPCodecTypeAudio); err != nil {
		return nil, err
	}
	if err := webrtc.ConfigureSimulcastExtensionHeaders(m); err != nil {
		return nil, err
	}
	reg := &interceptor.Registry{}
	if err := webrtc.RegisterDefaultInterceptors(m, reg); err != nil { // NACK, RTCP reports, TWCC, stats
		return nil, err
	}

	se := webrtc.SettingEngine{}
	port := envInt("PION_UDP_PORT", 5000)
	mux, err := ice.NewMultiUDPMuxFromPort(port)
	if err != nil {
		return nil, fmt.Errorf("listen on UDP %d: %w", port, err)
	}
	se.SetICEUDPMux(mux)
	networks := []webrtc.NetworkType{webrtc.NetworkTypeUDP4, webrtc.NetworkTypeUDP6}
	if tcp := envInt("PION_TCP_PORT", 0); tcp > 0 { // ICE over TCP for networks that block UDP
		l, err := net.Listen("tcp", fmt.Sprintf(":%d", tcp))
		if err != nil {
			return nil, fmt.Errorf("listen on TCP %d: %w", tcp, err)
		}
		se.SetICETCPMux(webrtc.NewICETCPMux(nil, l, 8))
		networks = append(networks, webrtc.NetworkTypeTCP4, webrtc.NetworkTypeTCP6)
	}
	se.SetNetworkTypes(networks)
	if ip := os.Getenv("PION_PUBLIC_IP"); ip != "" { // container IPs are unreachable from the browser
		se.SetNAT1To1IPs([]string{ip}, webrtc.ICECandidateTypeHost)
	}
	log.Printf("media on UDP %d (TCP %d)", port, envInt("PION_TCP_PORT", 0))
	return webrtc.NewAPI(webrtc.WithMediaEngine(m), webrtc.WithInterceptorRegistry(reg), webrtc.WithSettingEngine(se)), nil
}

func newPeerConnection() (*webrtc.PeerConnection, error) {
	a, err := sharedAPI()
	if err != nil {
		return nil, err
	}
	return a.NewPeerConnection(webrtc.Configuration{ICEServers: iceServers()})
}

func (s *Session) NewPeerConnection() (*webrtc.PeerConnection, error) {
	pc, err := newPeerConnection()
	if err != nil {
		return nil, err
	}
	pc.OnTrack(func(track *webrtc.TrackRemote, receiver *webrtc.RTPReceiver) {
		if track.Kind() == webrtc.RTPCodecTypeAudio {
			s.HandleIncomingAudio(track)
		}
	})
	return pc, nil
}

func envInt(name string, def int) int {
	if v, err := strconv.Atoi(os.Getenv(name)); err == nil {
		return v
	}
	return def
}

// iceServers reads the same STUN_SERVER / TURN_* settings as the Python server. With TURN_SECRET
// (coturn use-auth-secret) each peer connection gets fresh time-limited credentials, like the browser does.
func iceServers() []webrtc.ICEServer {
	stun := os.Getenv("STUN_SERVER")
	if stun == "" {
		stun = "stun:stun.l.google.com:19302"
	}
	servers := []webrtc.ICEServer{{URLs: []string{stun}}}
	if !strings.EqualFold(os.Getenv("TURN_ENABLED"), "true") || os.Getenv("TURN_URL") == "" {
		return servers
	}
	user, cred := os.Getenv("TURN_USERNAME"), os.Getenv("TURN_CREDENTIAL")
	if secret := os.Getenv("TURN_SECRET"); secret != "" {
		user = fmt.Sprintf("%d:voxwire-sfu", time.Now().Add(24*time.Hour).Unix())
		mac := hmac.New(sha1.New, []byte(secret))
		mac.Write([]byte(user))
		cred = base64.StdEncoding.EncodeToString(mac.Sum(nil))
	}
	if user == "" {
		return servers
	}
	var urls []string
	for _, u := range strings.Split(os.Getenv("TURN_URL"), ",") {
		if u = strings.TrimSpace(u); u != "" {
			urls = append(urls, u)
		}
	}
	return append(servers, webrtc.ICEServer{URLs: urls, Username: user, Credential: cred})
}

package sfu

import (
	"os"
	"strconv"
	"strings"

	"github.com/pion/webrtc/v3"
)

func (s *Session) NewPeerConnection() (*webrtc.PeerConnection, error) {
	// One UDP port per peer connection; Docker must publish this same range. Container IPs are unreachable from the browser.
	se := webrtc.SettingEngine{}
	if err := se.SetEphemeralUDPPortRange(envPort("PION_UDP_PORT_MIN", 5000), envPort("PION_UDP_PORT_MAX", 5100)); err != nil {
		return nil, err
	}
	if ip := os.Getenv("PION_PUBLIC_IP"); ip != "" {
		se.SetNAT1To1IPs([]string{ip}, webrtc.ICECandidateTypeHost)
	}
	m := &webrtc.MediaEngine{}
	if err := m.RegisterDefaultCodecs(); err != nil {
		return nil, err
	}
	api := webrtc.NewAPI(webrtc.WithMediaEngine(m), webrtc.WithSettingEngine(se))

	pc, err := api.NewPeerConnection(webrtc.Configuration{ICEServers: iceServers()})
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

func envPort(name string, def uint16) uint16 {
	if v, err := strconv.ParseUint(os.Getenv(name), 10, 16); err == nil {
		return uint16(v)
	}
	return def
}

// iceServers reads the same STUN_SERVER / TURN_* settings as the Python server.
func iceServers() []webrtc.ICEServer {
	stun := os.Getenv("STUN_SERVER")
	if stun == "" {
		stun = "stun:stun.l.google.com:19302"
	}
	servers := []webrtc.ICEServer{{URLs: []string{stun}}}
	if strings.EqualFold(os.Getenv("TURN_ENABLED"), "true") && os.Getenv("TURN_URL") != "" && os.Getenv("TURN_USERNAME") != "" {
		servers = append(servers, webrtc.ICEServer{
			URLs:       strings.Split(os.Getenv("TURN_URL"), ","),
			Username:   os.Getenv("TURN_USERNAME"),
			Credential: os.Getenv("TURN_CREDENTIAL"),
		})
	}
	return servers
}

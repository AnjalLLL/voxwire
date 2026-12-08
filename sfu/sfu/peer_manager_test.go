package sfu

import "testing"

func TestICEServersFromEnv(t *testing.T) {
	t.Setenv("STUN_SERVER", "stun:example.com:3478")
	t.Setenv("TURN_ENABLED", "true")
	t.Setenv("TURN_URL", "turn:t.example.com:3478,turns:t.example.com:443?transport=tcp")
	t.Setenv("TURN_USERNAME", "u")
	t.Setenv("TURN_CREDENTIAL", "p")
	s := iceServers()
	if len(s) != 2 || s[0].URLs[0] != "stun:example.com:3478" || len(s[1].URLs) != 2 || s[1].Username != "u" {
		t.Fatalf("unexpected ICE servers: %+v", s)
	}
	t.Setenv("PION_TCP_PORT", "6000")
	if envInt("PION_TCP_PORT", 0) != 6000 || envInt("PION_UDP_PORT_UNSET", 5000) != 5000 {
		t.Fatal("port env not read")
	}
}

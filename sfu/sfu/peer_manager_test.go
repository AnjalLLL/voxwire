package sfu

import (
	"crypto/hmac"
	"crypto/sha1"
	"encoding/base64"
	"strings"
	"testing"
)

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

func TestICEServersSignTURNWithSecret(t *testing.T) {
	t.Setenv("TURN_ENABLED", "true")
	t.Setenv("TURN_URL", "turn:t.example.com:3478")
	t.Setenv("TURN_USERNAME", "")
	t.Setenv("TURN_SECRET", "s3cret")
	s := iceServers()
	if len(s) != 2 {
		t.Fatalf("want STUN + TURN, got %+v", s)
	}
	user := s[1].Username
	mac := hmac.New(sha1.New, []byte("s3cret"))
	mac.Write([]byte(user))
	if s[1].Credential != base64.StdEncoding.EncodeToString(mac.Sum(nil)) || !strings.HasSuffix(user, ":voxwire-sfu") {
		t.Fatalf("bad TURN credentials: %+v", s[1])
	}
	t.Setenv("TURN_SECRET", "")
	if len(iceServers()) != 1 {
		t.Fatal("TURN without any credentials should be skipped")
	}
}

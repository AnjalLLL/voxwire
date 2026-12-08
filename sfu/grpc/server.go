package grpc

import (
	"context"
	"encoding/json"
	"io"
	"log"
	"strings"
	"sync"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	pb "github.com/AnjalLLL/voxwire/sfu/grpc/proto" // This assumes the generated code is here
	"github.com/AnjalLLL/voxwire/sfu/sfu"
)

type Server struct {
	pb.UnimplementedSFUServiceServer
	mu       sync.RWMutex
	sessions map[string]*sfu.Session
	rooms    map[string]*sfu.Room
}

func NewServer() *Server {
	return &Server{
		sessions: make(map[string]*sfu.Session),
		rooms:    make(map[string]*sfu.Room),
	}
}

func (s *Server) CreateSession(ctx context.Context, req *pb.CreateSessionRequest) (*pb.CreateSessionResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	if old, ok := s.sessions[req.SessionId]; ok {
		old.Close()
	}
	s.sessions[req.SessionId] = sfu.NewSession(req.SessionId)

	return &pb.CreateSessionResponse{SessionId: req.SessionId}, nil
}

func (s *Server) ProcessOffer(ctx context.Context, req *pb.OfferRequest) (*pb.AnswerResponse, error) {
	s.mu.RLock()
	session, ok := s.sessions[req.SessionId]
	s.mu.RUnlock()

	if !ok {
		return nil, status.Errorf(codes.NotFound, "session %s not found", req.SessionId)
	}

	answer, err := session.ProcessOffer(req.Sdp)
	if err != nil {
		return nil, err
	}

	return &pb.AnswerResponse{Sdp: answer}, nil
}

func (s *Server) AddIceCandidate(ctx context.Context, req *pb.IceCandidateRequest) (*pb.Empty, error) {
	s.mu.RLock()
	session, ok := s.sessions[req.SessionId]
	s.mu.RUnlock()

	if ok {
		session.AddIceCandidate(req.CandidateJson)
	}
	return &pb.Empty{}, nil
}

func (s *Server) StreamAudioToPion(stream pb.SFUService_StreamAudioToPionServer) error {
	for {
		chunk, err := stream.Recv()
		if err == io.EOF {
			return stream.SendAndClose(&pb.Empty{})
		}
		if err != nil {
			return err
		}

		s.mu.RLock()
		session, ok := s.sessions[chunk.SessionId]
		s.mu.RUnlock()

		if ok {
			session.PlayAudio(chunk.PcmData, int(chunk.SampleRate))
		}
	}
}

func (s *Server) StreamAudioFromPion(req *pb.SessionID, stream pb.SFUService_StreamAudioFromPionServer) error {
	s.mu.RLock()
	session, ok := s.sessions[req.SessionId]
	s.mu.RUnlock()

	if !ok {
		return status.Errorf(codes.NotFound, "session %s not found", req.SessionId)
	}

	pcmChan := session.GetAudioStream()
	for {
		select {
		case <-session.Done():
			return nil
		case <-stream.Context().Done():
			return nil
		case pcm := <-pcmChan:
			err := stream.Send(&pb.AudioChunk{SessionId: req.SessionId, PcmData: pcm, SampleRate: 16000})
			if err != nil {
				return err
			}
		}
	}
}

func (s *Server) EndSession(ctx context.Context, req *pb.SessionID) (*pb.Empty, error) {
	s.mu.Lock()
	session, ok := s.sessions[req.SessionId]
	delete(s.sessions, req.SessionId)
	s.mu.Unlock()

	if ok {
		session.Close()
	}
	return &pb.Empty{}, nil
}

func (s *Server) room(id string, create bool) *sfu.Room {
	s.mu.Lock()
	defer s.mu.Unlock()
	r := s.rooms[id]
	if r == nil && create {
		r = sfu.NewRoom(id, func(r *sfu.Room) {
			s.mu.Lock()
			if s.rooms[r.ID] == r {
				delete(s.rooms, r.ID)
			}
			s.mu.Unlock()
		})
		s.rooms[id] = r
	}
	return r
}

type joinMsg struct {
	Type         string `json:"type"`
	Room         string `json:"room"`
	Identity     string `json:"identity"`
	CanPublish   bool   `json:"can_publish"`
	CanSubscribe bool   `json:"can_subscribe"`
	Muted        bool   `json:"muted"`
}

// RoomSignal relays one participant's signaling. The Python server authenticates the participant
// and sends the join; when either side ends the stream the participant leaves.
func (s *Server) RoomSignal(stream pb.SFUService_RoomSignalServer) error {
	first, err := stream.Recv()
	if err != nil {
		return err
	}
	var j joinMsg
	if err := json.Unmarshal([]byte(first.Json), &j); err != nil || j.Type != "join" || j.Room == "" || j.Identity == "" {
		return status.Error(codes.InvalidArgument, "first message must be a join")
	}
	var peer *sfu.Peer
	for attempt := 0; attempt < 3; attempt++ { // the room may close between lookup and join
		if peer, err = s.room(j.Room, true).Join(j.Identity, j.CanPublish, j.CanSubscribe, j.Muted); err == nil {
			break
		}
	}
	if err != nil {
		return status.Error(codes.Unavailable, err.Error())
	}
	defer peer.Close()

	go func() {
		for {
			m, err := stream.Recv()
			if err != nil {
				peer.Close()
				return
			}
			if err := peer.Handle([]byte(m.Json)); err != nil {
				log.Printf("[room %s] %s: %v", j.Room, j.Identity, err)
				peer.Send(sfu.Msg{"type": "error", "message": err.Error()})
			}
		}
	}()
	for {
		select {
		case <-peer.Done():
			return nil
		case <-stream.Context().Done():
			return nil
		case b := <-peer.Out():
			if err := stream.Send(&pb.Json{Json: string(b)}); err != nil {
				return err
			}
		}
	}
}

type control struct {
	Action    string `json:"action"`
	Room      string `json:"room"`
	Identity  string `json:"identity"`
	Muted     bool   `json:"muted"`
	Active    bool   `json:"active"`
	SessionID string `json:"session_id"`
	ListenAll bool   `json:"listen_all"`
}

func (s *Server) RoomControl(ctx context.Context, req *pb.Json) (*pb.Json, error) {
	var c control
	if err := json.Unmarshal([]byte(req.Json), &c); err != nil {
		return nil, status.Error(codes.InvalidArgument, err.Error())
	}
	reply := func(v any) (*pb.Json, error) {
		b, _ := json.Marshal(v)
		return &pb.Json{Json: string(b)}, nil
	}
	switch c.Action {
	case "server_mute":
		r := s.room(c.Room, false)
		return reply(map[string]bool{"ok": r != nil && r.SetServerMuted(c.Identity, c.Muted)})
	case "agent_listen":
		if r := s.room(c.Room, false); r != nil && r.Agent() != nil {
			r.Agent().SetListening(c.Identity, c.Active)
			return reply(map[string]bool{"ok": true})
		}
		return reply(map[string]bool{"ok": false})
	case "add_agent":
		session := sfu.NewSession(c.SessionID)
		var err error
		for attempt := 0; attempt < 3; attempt++ {
			if err = s.room(c.Room, true).AddAgent(session, c.Identity, c.ListenAll); err == nil || !strings.Contains(err.Error(), "closed") {
				break
			}
		}
		if err != nil {
			session.Close()
			return nil, status.Error(codes.FailedPrecondition, err.Error())
		}
		s.mu.Lock()
		if old := s.sessions[c.SessionID]; old != nil {
			old.Close()
		}
		s.sessions[c.SessionID] = session
		s.mu.Unlock()
		return reply(map[string]bool{"ok": true})
	case "stats":
		s.mu.RLock()
		rooms := make([]*sfu.Room, 0, len(s.rooms))
		for _, r := range s.rooms {
			rooms = append(rooms, r)
		}
		s.mu.RUnlock()
		var st sfu.Stats
		participants := 0
		for _, r := range rooms {
			participants += r.PeerCount()
			r.AddStats(&st)
		}
		jitter := 0.0
		if st.JitterCount > 0 {
			jitter = st.JitterSum / float64(st.JitterCount)
		}
		s.mu.RLock()
		calls := len(s.sessions)
		s.mu.RUnlock()
		return reply(map[string]any{"rooms": len(rooms), "participants": participants, "sessions": calls,
			"packets_received": st.PacketsReceived, "packets_lost": st.PacketsLost,
			"bytes_received": st.BytesReceived, "bytes_sent": st.BytesSent, "jitter_seconds": jitter})
	}
	return nil, status.Errorf(codes.InvalidArgument, "unknown action %q", c.Action)
}

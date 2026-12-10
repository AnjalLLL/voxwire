package main

import (
	"log"
	"net"
	"os"
	"time"

	"github.com/AnjalLLL/voxwire/sfu/grpc"
	pb "github.com/AnjalLLL/voxwire/sfu/grpc/proto"
	"github.com/AnjalLLL/voxwire/sfu/sfu"
	grpc_lib "google.golang.org/grpc"
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" { // for Docker HEALTHCHECK: is the gRPC port answering?
		c, err := net.DialTimeout("tcp", "127.0.0.1:50051", 2*time.Second)
		if err != nil {
			os.Exit(1)
		}
		c.Close()
		return
	}
	lis, err := net.Listen("tcp", ":50051")
	if err != nil {
		log.Fatalf("failed to listen: %v", err)
	}
	s := grpc_lib.NewServer()
	
	server := grpc.NewServer()
	pb.RegisterSFUServiceServer(s, server)
	
	if err := sfu.OpenMediaPorts(); err != nil {
		log.Fatalf("media ports: %v", err)
	}
	log.Println("Pion gRPC server listening on :50051")
	if err := s.Serve(lis); err != nil {
		log.Fatalf("failed to serve: %v", err)
	}
}

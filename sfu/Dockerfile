FROM golang:1.24-alpine AS builder

# Install build dependencies for CGO (Opus, gRPC) and git for module resolution
RUN apk add --no-cache \
    protobuf-dev \
    protoc \
    gcc \
    musl-dev \
    pkgconf \
    opus-dev \
    opusfile-dev \
    git

# Install Go plugins for protoc
RUN go install google.golang.org/protobuf/cmd/protoc-gen-go@latest
RUN go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@v1.5.1
ENV PATH="$PATH:$(go env GOPATH)/bin"

WORKDIR /app

# Dependencies first (pinned by go.sum), so they cache between builds
COPY go.mod go.sum ./
RUN go mod download

# Copy the entire project
COPY . .

# Generate gRPC stubs into the correct directory
RUN protoc --go_out=. --go_opt=paths=source_relative \
    --go-grpc_out=. --go-grpc_opt=paths=source_relative \
    grpc/proto/sfu.proto

# Build the application
RUN go vet ./... && go test ./... && go build -o pion-sfu .

FROM alpine:latest
# Install runtime libraries
RUN apk add --no-cache opus opusfile

WORKDIR /app
COPY --from=builder /app/pion-sfu .
EXPOSE 50051 5000/udp 5000/tcp
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s CMD ["./pion-sfu", "healthcheck"]
CMD ["./pion-sfu"]

# syntax=docker/dockerfile:1
FROM golang:1.23-alpine AS builder

WORKDIR /src
COPY go.mod ./
COPY cmd ./cmd
COPY internal ./internal

# Resolve go.sum and build static Linux binary
RUN go mod tidy && CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/relay ./cmd/relay

FROM alpine:3.21
RUN apk add --no-cache ca-certificates tzdata && adduser -D -H -s /sbin/nologin relay
WORKDIR /app
COPY --from=builder /out/relay /app/relay
USER relay
EXPOSE 8080
ENTRYPOINT ["/app/relay"]

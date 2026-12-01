package httpproxy

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"io"
	"log/slog"
	"net"
	"net/http"
	"strings"
	"time"

	"github.com/gorilla/websocket"

	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/config"
	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/protocol"
	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/ratelimit"
	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/tunnel"
)

const chunkBytes = 256 * 1024

var hopByHop = map[string]bool{
	"connection":          true,
	"keep-alive":          true,
	"proxy-authenticate":  true,
	"proxy-authorization": true,
	"te":                  true,
	"trailers":            true,
	"transfer-encoding":   true,
	"upgrade":             true,
	"host":                true,
	"content-length":      true,
}

type Server struct {
	cfg      config.Config
	hub      *tunnel.Hub
	limiter  *ratelimit.PerIPLimiter
	upgrader websocket.Upgrader
}

func NewServer(cfg config.Config, hub *tunnel.Hub) *Server {
	return &Server{
		cfg:     cfg,
		hub:     hub,
		limiter: ratelimit.New(cfg.RateLimitRPS, cfg.RateLimitBurst),
		upgrader: websocket.Upgrader{
			ReadBufferSize:  64 * 1024,
			WriteBufferSize: 64 * 1024,
			CheckOrigin:     func(r *http.Request) bool { return true },
		},
	}
}

func (s *Server) Routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", s.handleHealthz)
	mux.HandleFunc("/ws/host", s.handleHostWS)
	mux.HandleFunc("/mcp", s.handleMCP)
	mux.HandleFunc("/mcp/", s.handleMCP)
	return mux
}

func (s *Server) handleHealthz(w http.ResponseWriter, r *http.Request) {
	online := s.hub.OnlineCount()
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":              true,
		"host_online":     online > 0,
		"connected_hosts": online,
	})
}

func (s *Server) handleHostWS(w http.ResponseWriter, r *http.Request) {
	if s.cfg.HostToken == "" {
		writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "RELAY_HOST_TOKEN is not configured"})
		return
	}
	supplied := r.Header.Get("X-Host-Token")
	if !secureEqual(supplied, s.cfg.HostToken) {
		slog.Warn("rejected host ws auth", "remote", clientIP(r))
		writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "invalid X-Host-Token"})
		return
	}
	hostID := strings.TrimSpace(r.Header.Get("X-Host-Id"))
	ws, err := s.upgrader.Upgrade(w, r, nil)
	if err != nil {
		slog.Warn("ws upgrade failed", "err", err)
		return
	}
	s.hub.ServeHost(hostID, ws)
}

func (s *Server) handleMCP(w http.ResponseWriter, r *http.Request) {
	ip := clientIP(r)
	if !s.limiter.Allow(ip) {
		writeJSON(w, http.StatusTooManyRequests, map[string]string{"error": "rate limit exceeded"})
		return
	}

	if s.cfg.ClientToken != "" {
		if !verifyBearer(r.Header.Get("Authorization"), s.cfg.ClientToken) {
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "invalid or missing Bearer token"})
			return
		}
	}

	host, err := s.hub.PickHost(strings.TrimSpace(r.Header.Get("X-Host-Id")))
	if err != nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "Windows host is offline"})
		return
	}

	reqID := newReqID()
	respCh, err := host.RegisterRequest(reqID)
	if err != nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "host tunnel closed"})
		return
	}
	defer host.UnregisterRequest(reqID)

	fwdHeaders := make(map[string]string, len(r.Header))
	for k, vals := range r.Header {
		if hopByHop[strings.ToLower(k)] || len(vals) == 0 {
			continue
		}
		fwdHeaders[k] = strings.Join(vals, ", ")
	}
	fwdHeaders["X-Forwarded-For"] = ip

	if err := host.Send(protocol.Frame{
		Type:    protocol.TypeReqStart,
		ReqID:   reqID,
		Method:  r.Method,
		Path:    r.URL.Path,
		Query:   r.URL.RawQuery,
		Headers: fwdHeaders,
	}); err != nil {
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": "failed to dispatch request to host"})
		return
	}

	// Stream request body with strict max body cap
	if r.Body != nil {
		limited := http.MaxBytesReader(w, r.Body, s.cfg.MaxBodyBytes)
		buf := make([]byte, chunkBytes)
		for {
			n, readErr := limited.Read(buf)
			if n > 0 {
				if err := host.Send(protocol.Frame{
					Type:    protocol.TypeReqChunk,
					ReqID:   reqID,
					DataB64: base64.StdEncoding.EncodeToString(buf[:n]),
				}); err != nil {
					writeJSON(w, http.StatusBadGateway, map[string]string{"error": "tunnel broken during upload"})
					return
				}
			}
			if readErr == io.EOF {
				break
			}
			if readErr != nil {
				_ = host.Send(protocol.Frame{Type: protocol.TypeReqCancel, ReqID: reqID})
				writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "request body too large or unreadable"})
				return
			}
		}
	}

	if err := host.Send(protocol.Frame{Type: protocol.TypeReqEnd, ReqID: reqID}); err != nil {
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": "failed to finalize tunneled request"})
		return
	}

	flusher, canFlush := w.(http.Flusher)
	headersWritten := false
	timer := time.NewTimer(s.cfg.RequestTimeout)
	defer timer.Stop()

	for {
		select {
		case <-r.Context().Done():
			_ = host.Send(protocol.Frame{Type: protocol.TypeReqCancel, ReqID: reqID})
			return
		case <-timer.C:
			_ = host.Send(protocol.Frame{Type: protocol.TypeReqCancel, ReqID: reqID})
			if !headersWritten {
				writeJSON(w, http.StatusGatewayTimeout, map[string]string{"error": "host request timed out"})
			}
			return
		case frame, ok := <-respCh:
			if !ok {
				if !headersWritten {
					writeJSON(w, http.StatusBadGateway, map[string]string{"error": "host tunnel disconnected mid-request"})
				}
				return
			}
			switch frame.Type {
			case protocol.TypeResStart:
				for k, v := range frame.Headers {
					if hopByHop[strings.ToLower(k)] {
						continue
					}
					w.Header().Set(k, v)
				}
				status := frame.Status
				if status < 100 || status > 599 {
					status = http.StatusOK
				}
				w.WriteHeader(status)
				headersWritten = true
				if canFlush {
					flusher.Flush()
				}
			case protocol.TypeResChunk:
				if !headersWritten {
					w.WriteHeader(http.StatusOK)
					headersWritten = true
				}
				raw, err := base64.StdEncoding.DecodeString(frame.DataB64)
				if err != nil {
					continue
				}
				if _, err := w.Write(raw); err != nil {
					_ = host.Send(protocol.Frame{Type: protocol.TypeReqCancel, ReqID: reqID})
					return
				}
				if canFlush {
					flusher.Flush()
				}
			case protocol.TypeResEnd:
				if !headersWritten {
					w.WriteHeader(http.StatusNoContent)
				}
				return
			case protocol.TypeResError:
				if !headersWritten {
					status := frame.Status
					if status < 400 || status > 599 {
						status = http.StatusBadGateway
					}
					writeJSON(w, status, map[string]string{"error": frame.Error})
				}
				return
			}
		}
	}
}

func verifyBearer(header, expected string) bool {
	parts := strings.SplitN(strings.TrimSpace(header), " ", 2)
	if len(parts) != 2 || !strings.EqualFold(parts[0], "bearer") {
		return false
	}
	return secureEqual(strings.TrimSpace(parts[1]), expected)
}

func secureEqual(a, b string) bool {
	if len(a) == 0 || len(b) == 0 {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1
}

func clientIP(r *http.Request) string {
	if xff := r.Header.Get("X-Forwarded-For"); xff != "" {
		return strings.TrimSpace(strings.Split(xff, ",")[0])
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err == nil {
		return host
	}
	return r.RemoteAddr
}

func newReqID() string {
	b := make([]byte, 12)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

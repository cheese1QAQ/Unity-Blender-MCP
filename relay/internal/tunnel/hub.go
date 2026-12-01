package tunnel

import (
	"encoding/json"
	"errors"
	"log/slog"
	"sync"
	"time"

	"github.com/gorilla/websocket"

	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/protocol"
)

var (
	ErrNoHostOnline = errors.New("no Windows host is currently connected to relay")
	ErrHostClosed   = errors.New("host tunnel disconnected")
)

type HostConn struct {
	ID          string
	ConnectedAt time.Time

	ws      *websocket.Conn
	writeMu sync.Mutex

	pendingMu sync.Mutex
	pending   map[string]chan protocol.Frame

	closedOnce sync.Once
	closedCh   chan struct{}
}

func newHostConn(id string, ws *websocket.Conn) *HostConn {
	return &HostConn{
		ID:          id,
		ConnectedAt: time.Now(),
		ws:          ws,
		pending:     make(map[string]chan protocol.Frame),
		closedCh:    make(chan struct{}),
	}
}

func (h *HostConn) Send(frame protocol.Frame) error {
	payload, err := json.Marshal(frame)
	if err != nil {
		return err
	}
	h.writeMu.Lock()
	defer h.writeMu.Unlock()
	_ = h.ws.SetWriteDeadline(time.Now().Add(30 * time.Second))
	return h.ws.WriteMessage(websocket.TextMessage, payload)
}

func (h *HostConn) RegisterRequest(reqID string) (chan protocol.Frame, error) {
	select {
	case <-h.closedCh:
		return nil, ErrHostClosed
	default:
	}
	ch := make(chan protocol.Frame, 64)
	h.pendingMu.Lock()
	defer h.pendingMu.Unlock()
	select {
	case <-h.closedCh:
		return nil, ErrHostClosed
	default:
		h.pending[reqID] = ch
		return ch, nil
	}
}

func (h *HostConn) UnregisterRequest(reqID string) {
	h.pendingMu.Lock()
	if ch, ok := h.pending[reqID]; ok {
		delete(h.pending, reqID)
		close(ch)
	}
	h.pendingMu.Unlock()
}

func (h *HostConn) Close() {
	h.closedOnce.Do(func() {
		close(h.closedCh)
		_ = h.ws.Close()
		h.pendingMu.Lock()
		for id, ch := range h.pending {
			delete(h.pending, id)
			close(ch)
		}
		h.pendingMu.Unlock()
	})
}

func (h *HostConn) Closed() <-chan struct{} {
	return h.closedCh
}

func (h *HostConn) deliver(frame protocol.Frame) {
	h.pendingMu.Lock()
	ch, ok := h.pending[frame.ReqID]
	h.pendingMu.Unlock()
	if !ok {
		return
	}
	select {
	case ch <- frame:
	case <-h.closedCh:
	}
}

// Hub tracks all online Windows host reverse tunnels.
type Hub struct {
	mu            sync.RWMutex
	hosts         map[string]*HostConn
	defaultHostID string
	heartbeat     time.Duration
}

func NewHub(defaultHostID string, heartbeat time.Duration) *Hub {
	if heartbeat <= 0 {
		heartbeat = 15 * time.Second
	}
	return &Hub{
		hosts:         make(map[string]*HostConn),
		defaultHostID: defaultHostID,
		heartbeat:     heartbeat,
	}
}

func (hub *Hub) ServeHost(hostID string, ws *websocket.Conn) {
	if hostID == "" {
		hostID = "default"
	}
	ws.SetReadLimit(8 * 1024 * 1024)
	conn := newHostConn(hostID, ws)

	hub.mu.Lock()
	if prev, exists := hub.hosts[hostID]; exists {
		slog.Info("replacing existing host tunnel", "host_id", hostID)
		prev.Close()
	}
	hub.hosts[hostID] = conn
	hub.mu.Unlock()

	slog.Info("host tunnel connected", "host_id", hostID)

	defer func() {
		conn.Close()
		hub.mu.Lock()
		if cur, ok := hub.hosts[hostID]; ok && cur == conn {
			delete(hub.hosts, hostID)
		}
		hub.mu.Unlock()
		slog.Info("host tunnel disconnected", "host_id", hostID)
	}()

	// Periodic heartbeat ping from relay to detect dead TCP sockets
	stopHB := make(chan struct{})
	defer close(stopHB)
	go func() {
		ticker := time.NewTicker(hub.heartbeat)
		defer ticker.Stop()
		for {
			select {
			case <-ticker.C:
				if err := conn.Send(protocol.Frame{
					Type: protocol.TypePing,
					TsMs: time.Now().UnixMilli(),
				}); err != nil {
					conn.Close()
					return
				}
			case <-stopHB:
			case <-conn.Closed():
				return
			}
		}
	}()

	for {
		_ = ws.SetReadDeadline(time.Now().Add(hub.heartbeat * 3))
		_, data, err := ws.ReadMessage()
		if err != nil {
			return
		}
		var frame protocol.Frame
		if err := json.Unmarshal(data, &frame); err != nil {
			slog.Warn("ignoring invalid frame from host", "host_id", hostID, "err", err)
			continue
		}
		switch frame.Type {
		case protocol.TypePing:
			_ = conn.Send(protocol.Frame{Type: protocol.TypePong, TsMs: frame.TsMs})
		case protocol.TypePong:
			// Heartbeat acknowledged; read deadline already extended
		case protocol.TypeResStart, protocol.TypeResChunk, protocol.TypeResEnd, protocol.TypeResError:
			conn.deliver(frame)
		}
	}
}

func (hub *Hub) PickHost(requestedID string) (*HostConn, error) {
	hub.mu.RLock()
	defer hub.mu.RUnlock()

	if requestedID != "" {
		if h, ok := hub.hosts[requestedID]; ok {
			return h, nil
		}
		return nil, ErrNoHostOnline
	}
	if hub.defaultHostID != "" {
		if h, ok := hub.hosts[hub.defaultHostID]; ok {
			return h, nil
		}
	}
	for _, h := range hub.hosts {
		return h, nil
	}
	return nil, ErrNoHostOnline
}

func (hub *Hub) OnlineCount() int {
	hub.mu.RLock()
	defer hub.mu.RUnlock()
	return len(hub.hosts)
}

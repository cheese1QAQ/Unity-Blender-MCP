package protocol

const (
	TypePing      = "ping"
	TypePong      = "pong"
	TypeReqStart  = "req_start"
	TypeReqChunk  = "req_chunk"
	TypeReqEnd    = "req_end"
	TypeReqCancel = "req_cancel"
	TypeResStart  = "res_start"
	TypeResChunk  = "res_chunk"
	TypeResEnd    = "res_end"
	TypeResError  = "res_error"
)

// Frame is the multiplexed JSON WebSocket message exchanged between Relay and Windows Host.
type Frame struct {
	Type    string            `json:"type"`
	ReqID   string            `json:"req_id,omitempty"`
	Method  string            `json:"method,omitempty"`
	Path    string            `json:"path,omitempty"`
	Query   string            `json:"query,omitempty"`
	Headers map[string]string `json:"headers,omitempty"`
	Status  int               `json:"status,omitempty"`
	DataB64 string            `json:"data_b64,omitempty"`
	Error   string            `json:"error,omitempty"`
	TsMs    int64             `json:"ts_ms,omitempty"`
}

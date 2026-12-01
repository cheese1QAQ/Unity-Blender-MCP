package config

import (
	"os"
	"strconv"
	"time"
)

type Config struct {
	ListenAddr       string
	HostToken        string
	ClientToken      string
	DefaultHostID    string
	MaxBodyBytes     int64
	RateLimitRPS     float64
	RateLimitBurst   int
	HeartbeatEvery   time.Duration
	RequestTimeout   time.Duration
	TLSCertFile      string
	TLSKeyFile       string
	AutoCertDomain   string
	AutoCertCacheDir string
	AutoCertHTTPAddr string
}

func Load() Config {
	return Config{
		ListenAddr:       envStr("RELAY_LISTEN_ADDR", ":8080"),
		HostToken:        envStr("RELAY_HOST_TOKEN", ""),
		ClientToken:      envStr("RELAY_CLIENT_TOKEN", ""),
		DefaultHostID:    envStr("RELAY_DEFAULT_HOST_ID", ""),
		MaxBodyBytes:     envInt64("RELAY_MAX_BODY_BYTES", 20*1024*1024),
		RateLimitRPS:     envFloat("RELAY_RATE_LIMIT_RPS", 20.0),
		RateLimitBurst:   envInt("RELAY_RATE_LIMIT_BURST", 40),
		HeartbeatEvery:   time.Duration(envInt("RELAY_HEARTBEAT_SEC", 15)) * time.Second,
		RequestTimeout:   time.Duration(envInt("RELAY_REQUEST_TIMEOUT_SEC", 300)) * time.Second,
		TLSCertFile:      envStr("RELAY_TLS_CERT", ""),
		TLSKeyFile:       envStr("RELAY_TLS_KEY", ""),
		AutoCertDomain:   envStr("RELAY_AUTOCERT_DOMAIN", ""),
		AutoCertCacheDir: envStr("RELAY_AUTOCERT_CACHE_DIR", "./certs"),
		AutoCertHTTPAddr: envStr("RELAY_AUTOCERT_HTTP_ADDR", ":80"),
	}
}

func envStr(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func envInt(key string, def int) int {
	if v := os.Getenv(key); v != "" {
		if n, err := strconv.Atoi(v); err == nil && n > 0 {
			return n
		}
	}
	return def
}

func envInt64(key string, def int64) int64 {
	if v := os.Getenv(key); v != "" {
		if n, err := strconv.ParseInt(v, 10, 64); err == nil && n > 0 {
			return n
		}
	}
	return def
}

func envFloat(key string, def float64) float64 {
	if v := os.Getenv(key); v != "" {
		if f, err := strconv.ParseFloat(v, 64); err == nil && f > 0 {
			return f
		}
	}
	return def
}

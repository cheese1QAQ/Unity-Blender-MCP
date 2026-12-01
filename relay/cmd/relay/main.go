package main

import (
	"context"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/config"
	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/httpproxy"
	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/tlsutil"
	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/tunnel"
)

func main() {
	cfg := config.Load()
	if cfg.HostToken == "" {
		slog.Error("RELAY_HOST_TOKEN must be set before starting relay")
		os.Exit(1)
	}

	tlsSetup, err := tlsutil.Build(cfg)
	if err != nil {
		slog.Error("failed to initialize TLS", "err", err)
		os.Exit(1)
	}

	hub := tunnel.NewHub(cfg.DefaultHostID, cfg.HeartbeatEvery)
	proxy := httpproxy.NewServer(cfg, hub)

	srv := &http.Server{
		Addr:              cfg.ListenAddr,
		Handler:           proxy.Routes(),
		TLSConfig:         tlsSetup.TLSConfig,
		ReadHeaderTimeout: 15 * time.Second,
	}

	errCh := make(chan error, 1)
	go func() {
		slog.Info("unity-blender-mcp relay listening",
			"addr", cfg.ListenAddr,
			"tls_mode", tlsSetup.Mode,
			"client_auth_enabled", cfg.ClientToken != "",
			"max_body_bytes", cfg.MaxBodyBytes,
		)
		if tlsSetup.TLSConfig != nil {
			errCh <- srv.ListenAndServeTLS("", "")
		} else {
			errCh <- srv.ListenAndServe()
		}
	}()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)

	select {
	case sig := <-sigCh:
		slog.Info("shutting down relay", "signal", sig.String())
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		tlsSetup.Close(ctx)
		_ = srv.Shutdown(ctx)
	case err := <-errCh:
		if err != nil && err != http.ErrServerClosed {
			slog.Error("relay server failed", "err", err)
			os.Exit(1)
		}
	}
}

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
	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/tunnel"
)

func main() {
	cfg := config.Load()
	if cfg.HostToken == "" {
		slog.Error("RELAY_HOST_TOKEN must be set before starting relay")
		os.Exit(1)
	}

	hub := tunnel.NewHub(cfg.DefaultHostID, cfg.HeartbeatEvery)
	proxy := httpproxy.NewServer(cfg, hub)

	srv := &http.Server{
		Addr:              cfg.ListenAddr,
		Handler:           proxy.Routes(),
		ReadHeaderTimeout: 15 * time.Second,
	}

	errCh := make(chan error, 1)
	go func() {
		slog.Info("unity-blender-mcp relay listening",
			"addr", cfg.ListenAddr,
			"client_auth_enabled", cfg.ClientToken != "",
			"max_body_bytes", cfg.MaxBodyBytes,
		)
		errCh <- srv.ListenAndServe()
	}()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)

	select {
	case sig := <-sigCh:
		slog.Info("shutting down relay", "signal", sig.String())
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_ = srv.Shutdown(ctx)
	case err := <-errCh:
		if err != nil && err != http.ErrServerClosed {
			slog.Error("relay server failed", "err", err)
			os.Exit(1)
		}
	}
}

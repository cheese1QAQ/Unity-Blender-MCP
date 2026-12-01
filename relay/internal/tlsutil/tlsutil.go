package tlsutil

import (
	"context"
	"crypto/tls"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"sync"
	"time"

	"golang.org/x/crypto/acme/autocert"

	"github.com/cheese1QAQ/Unity-Blender-MCP/relay/internal/config"
)

// Setup holds the configured TLS settings and optional background ACME HTTP-01 server.
type Setup struct {
	TLSConfig   *tls.Config
	Mode        string // "none" | "cert_file" | "autocert"
	acmeServer  *http.Server
}

func (s *Setup) Close(ctx context.Context) {
	if s.acmeServer != nil {
		_ = s.acmeServer.Shutdown(ctx)
	}
}

// reloadableCert loads a PEM cert/key pair and transparently reloads when files change on disk.
type reloadableCert struct {
	certPath string
	keyPath  string

	mu        sync.RWMutex
	cert      *tls.Certificate
	certMtime time.Time
	keyMtime  time.Time
	lastCheck time.Time
}

func newReloadableCert(certPath, keyPath string) (*reloadableCert, error) {
	r := &reloadableCert{certPath: certPath, keyPath: keyPath}
	if err := r.reloadLocked(); err != nil {
		return nil, err
	}
	return r, nil
}

func (r *reloadableCert) reloadLocked() error {
	cInfo, err := os.Stat(r.certPath)
	if err != nil {
		return fmt.Errorf("stat TLS cert %q: %w", r.certPath, err)
	}
	kInfo, err := os.Stat(r.keyPath)
	if err != nil {
		return fmt.Errorf("stat TLS key %q: %w", r.keyPath, err)
	}
	loaded, err := tls.LoadX509KeyPair(r.certPath, r.keyPath)
	if err != nil {
		return fmt.Errorf("load TLS keypair: %w", err)
	}
	r.cert = &loaded
	r.certMtime = cInfo.ModTime()
	r.keyMtime = kInfo.ModTime()
	r.lastCheck = time.Now()
	return nil
}

func (r *reloadableCert) getCertificate(_ *tls.ClientHelloInfo) (*tls.Certificate, error) {
	r.mu.RLock()
	needCheck := time.Since(r.lastCheck) > 60*time.Second
	cur := r.cert
	r.mu.RUnlock()

	if !needCheck {
		return cur, nil
	}

	r.mu.Lock()
	defer r.mu.Unlock()
	if time.Since(r.lastCheck) <= 60*time.Second {
		return r.cert, nil
	}
	r.lastCheck = time.Now()
	cInfo, err1 := os.Stat(r.certPath)
	kInfo, err2 := os.Stat(r.keyPath)
	if err1 == nil && err2 == nil && (!cInfo.ModTime().Equal(r.certMtime) || !kInfo.ModTime().Equal(r.keyMtime)) {
		if err := r.reloadLocked(); err != nil {
			slog.Warn("TLS cert hot-reload failed, keeping previous cert", "err", err)
		} else {
			slog.Info("TLS certificate hot-reloaded from disk", "cert", r.certPath)
		}
	}
	return r.cert, nil
}

// Build constructs native TLS configuration when cert/key files or autocert domain are configured.
func Build(cfg config.Config) (*Setup, error) {
	// Priority 1: Explicit cert + key files (does not touch port 80 or 443)
	if cfg.TLSCertFile != "" || cfg.TLSKeyFile != "" {
		if cfg.TLSCertFile == "" || cfg.TLSKeyFile == "" {
			return nil, fmt.Errorf("both RELAY_TLS_CERT and RELAY_TLS_KEY must be set together")
		}
		reloader, err := newReloadableCert(cfg.TLSCertFile, cfg.TLSKeyFile)
		if err != nil {
			return nil, err
		}
		return &Setup{
			Mode: "cert_file",
			TLSConfig: &tls.Config{
				MinVersion:     tls.VersionTLS12,
				GetCertificate: reloader.getCertificate,
			},
		}, nil
	}

	// Priority 2: Built-in Let's Encrypt ACME HTTP-01 (uses port 80 for validation, serves HTTPS on ListenAddr e.g. :8443)
	if cfg.AutoCertDomain != "" {
		if err := os.MkdirAll(cfg.AutoCertCacheDir, 0o700); err != nil {
			return nil, fmt.Errorf("create autocert cache dir %q: %w", cfg.AutoCertCacheDir, err)
		}
		mgr := &autocert.Manager{
			Prompt:     autocert.AcceptTOS,
			HostPolicy: autocert.HostWhitelist(cfg.AutoCertDomain),
			Cache:      autocert.DirCache(cfg.AutoCertCacheDir),
		}

		acmeSrv := &http.Server{
			Addr:              cfg.AutoCertHTTPAddr,
			Handler:           mgr.HTTPHandler(nil),
			ReadHeaderTimeout: 10 * time.Second,
		}
		go func() {
			slog.Info("starting ACME HTTP-01 challenge listener",
				"addr", cfg.AutoCertHTTPAddr,
				"domain", cfg.AutoCertDomain,
			)
			if err := acmeSrv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
				slog.Error("ACME HTTP-01 listener stopped (ensure port 80 is free for certificate issuance/renewal)",
					"addr", cfg.AutoCertHTTPAddr,
					"err", err,
				)
			}
		}()

		tlsCfg := mgr.TLSConfig()
		tlsCfg.MinVersion = tls.VersionTLS12
		return &Setup{
			Mode:       "autocert",
			TLSConfig:  tlsCfg,
			acmeServer: acmeSrv,
		}, nil
	}

	return &Setup{Mode: "none"}, nil
}

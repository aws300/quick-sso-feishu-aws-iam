// Command server runs the OA MCP connector for Amazon Quick.
//
// The configuration is read from the file named by -c, else by CONFIG_PATH,
// else from configs/config.yaml. Secrets come from environment variables
// referenced in the file as ${NAME}.
//
//	server [-c config.yaml]
//	server hash-secret          # reads a client secret on stdin, prints its SHA-256 for the config
package main

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/app"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == "hash-secret" {
		line, _ := bufio.NewReader(os.Stdin).ReadString('\n')
		h := sha256.Sum256([]byte(strings.TrimRight(line, "\r\n")))
		fmt.Println(hex.EncodeToString(h[:]))
		return
	}
	path := flag.String("c", "", "config file (default $CONFIG_PATH or configs/config.yaml)")
	flag.Parse()
	if *path == "" {
		*path = os.Getenv("CONFIG_PATH")
	}
	if *path == "" {
		*path = "configs/config.yaml"
	}
	if err := run(*path); err != nil {
		slog.Error("server stopped", "err", err.Error())
		os.Exit(1)
	}
}

func run(path string) error {
	cfg, err := config.Load(path)
	if err != nil {
		return err
	}
	var level slog.Level
	if err := level.UnmarshalText([]byte(cfg.Log.Level)); err != nil {
		return fmt.Errorf("log.level: %w", err)
	}
	log := slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{Level: level}))

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	initCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	a, err := app.New(initCtx, cfg, log, app.Options{})
	cancel()
	if err != nil {
		return err
	}
	defer a.Store.Close()

	srv := &http.Server{Addr: cfg.Server.Addr, Handler: a.Handler, ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout: 30 * time.Second, WriteTimeout: 5 * time.Minute, IdleTimeout: 2 * time.Minute}
	errc := make(chan error, 1)
	go func() { errc <- srv.ListenAndServe() }()
	log.Info("listening", "addr", cfg.Server.Addr, "public", cfg.Server.PublicBaseURL, "resource", cfg.Resource(),
		"oa_backend", cfg.OA.Backend, "store", map[bool]string{true: "redis", false: "memory"}[cfg.Store.Redis != ""])

	select {
	case err := <-errc:
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	case <-ctx.Done():
		log.Info("shutting down")
		sctx, c := context.WithTimeout(context.Background(), 20*time.Second)
		defer c()
		return srv.Shutdown(sctx)
	}
	return nil
}

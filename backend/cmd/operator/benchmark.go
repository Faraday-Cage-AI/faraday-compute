package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/evaluation"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/pyexec"
)

// Trusted operator command. Connection details and local paths never enter
// the queue. Only a worker with the reviewed manifest can claim its jobs.
func benchmarkCLI(args []string) error {
	usage := errors.New("operator benchmark plan|start|inspect|stop|resume|worker|promote|release-check manifest.json [job-id]")
	if len(args) < 2 || len(args) > 3 {
		return usage
	}
	action := args[0]
	needsID := action == "inspect" || action == "stop" || action == "resume"
	if needsID != (len(args) == 3) {
		return usage
	}
	var b evaluation.Benchmark
	raw, err := os.ReadFile(args[1])
	if err != nil {
		return err
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err = decoder.Decode(&b); err != nil {
		return err
	}
	var required struct{ Rules struct{ MinScore *float64 } }
	if json.Unmarshal(raw, &required) != nil || required.Rules.MinScore == nil {
		return errors.New("manifest requires an explicit Rules.MinScore")
	}
	kind, err := b.Kind()
	if err != nil {
		return err
	}
	var data []byte
	emit := json.NewEncoder(os.Stdout).Encode
	if action == "plan" || action == "start" || action == "worker" || action == "resume" {
		data, err = os.ReadFile(os.Getenv("FARADAY_BENCHMARK_DATA"))
		if err != nil {
			return err
		}
		cases, err := b.Cases(data)
		if err != nil {
			return err
		}
		if action == "plan" {
			return emit(map[string]any{"kind": kind, "cases": len(cases), "manifest": b})
		}
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	db, err := database.FromEnv(ctx)
	if err != nil {
		return err
	}
	if db == nil {
		return errors.New("benchmark requires PostgreSQL")
	}
	defer db.Close()
	schema := os.Getenv("FARADAY_BENCHMARK_SCHEMA")
	if schema == "" {
		schema = "home"
	}
	store := jobs.NewStore(db, schema)
	var resume string
	if needsID {
		j, err := store.Get(ctx, args[2])
		if err != nil {
			return err
		}
		if j.Kind != kind {
			return evaluation.ErrRules
		}
		if action == "inspect" {
			return emit(j)
		}
		if action == "stop" {
			j, err = store.Cancel(ctx, j.ID)
			if err != nil {
				return err
			}
			return emit(j)
		}
		resume = j.ID
	}
	switch action {
	case "start", "resume":
		var j jobs.Job
		err = db.Write(ctx, schema, func(q database.Queries) error {
			var e error
			j, e = b.Start(ctx, q, resume)
			return e
		})
		if err != nil {
			return err
		}
		return emit(j)
	case "promote", "release-check":
		err = db.Write(ctx, schema, func(q database.Queries) error {
			if action == "promote" {
				if err := b.Promote(ctx, q, "operator"); err != nil {
					return err
				}
			}
			return b.RequireRelease(ctx, q)
		})
		if err != nil {
			return err
		}
		return emit(map[string]string{"releasable": b.ArtifactSHA256})
	case "worker":
		endpoint := os.Getenv("FARADAY_BENCHMARK_ENDPOINT")
		a := pyexec.Adapter{Schema: schema, DataDir: os.Getenv("FARADAY_DATA_DIR"), Tenant: os.Getenv("FARADAY_TENANT"), Env: map[string]string{"FARADAY_DATABASE_URL": os.Getenv("FARADAY_DATABASE_URL")}}
		if endpoint == "" || a.DataDir == "" || a.Tenant == "" || a.Env["FARADAY_DATABASE_URL"] == "" {
			return errors.New("worker requires endpoint, data dir, tenant and direct database URL")
		}
		h, err := b.Handler(data, a.Handlers()[pyexec.HarborCheck.JobKind()], benchmarkProvider(endpoint))
		if err != nil {
			return err
		}
		runner := jobs.Runner{Store: store, Worker: fmt.Sprintf("benchmark-%d", os.Getpid()), Handlers: map[string]jobs.Handler{kind: h}}
		return runner.Run(ctx)
	default:
		return usage
	}
}

// The inference gateway must serve digest-addressed models and deduplicate
// retries after lease loss. Never forward held-out prompts across redirects.
func benchmarkProvider(endpoint string) evaluation.Completer {
	client := http.Client{Timeout: 60 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	return func(ctx context.Context, g []evaluation.Request) ([][]byte, error) {
		if len(g) != 1 {
			return nil, evaluation.ErrRules
		}
		body, err := json.Marshal(g[0])
		if err != nil {
			return nil, err
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Idempotency-Key", evaluation.RequestKey(ctx))
		resp, err := client.Do(req)
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		raw, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
		if err != nil {
			return nil, err
		}
		var reply struct{ Model string }
		if resp.StatusCode != 200 || json.Unmarshal(raw, &reply) != nil || reply.Model != g[0].Model {
			return nil, evaluation.ErrRules
		}
		return [][]byte{raw}, nil
	}
}

package database

import (
	"context"
	"errors"
	"fmt"
	neturl "net/url"
	"os"
	"os/exec"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
)

func TestInvalidConfiguration(t *testing.T) {
	for _, url := range []string{"", "postgres://host-pooler.example/db", "postgres://host/db?host=other-pooler.example"} {
		if _, err := Open(t.Context(), url, 1); err == nil {
			t.Fatal(url)
		}
	}
	for _, schema := range []string{"public", "ws_bad", "home, public", "home; RESET ALL", "ws-0123456789abcdef"} {
		if schemaPattern.MatchString(schema) {
			t.Fatal(schema)
		}
	}
}

func TestPythonUpgrade(t *testing.T) {
	url := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("set FARADAY_TEST_DATABASE_URL for integration tests")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 45*time.Second)
	defer cancel()
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	admin, err := pgx.Connect(ctx, url)
	must(err)
	defer admin.Close(context.Background())
	dbName := fmt.Sprintf("faraday_%d", time.Now().UnixNano())
	name := pgx.Identifier{dbName}.Sanitize()
	_, err = admin.Exec(ctx, "CREATE DATABASE "+name)
	must(err)
	defer func() {
		_, err := admin.Exec(context.Background(), "DROP DATABASE "+name+" WITH (FORCE)")
		if err != nil {
			t.Error(err)
		}
	}()
	fixture := func(stage string) {
		cmd := exec.CommandContext(ctx, "python3", "fixture.py", stage)
		cmd.Env = append(os.Environ(), "FIXTURE_DATABASE_URL="+url)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("%v: %s", err, out)
		}
	}
	u, err := neturl.Parse(url)
	must(err)
	u.Path = "/" + dbName
	q := u.Query()
	q.Del("dbname")
	u.RawQuery = q.Encode()
	url = u.String()
	fixture("seed")
	if d, err := Open(ctx, url, 1); !errors.Is(err, ErrMigration) {
		if d != nil {
			d.Close()
		}
		t.Fatalf("pending upgrade: %v", err)
	}
	fixture("upgrade")
	d, err := Open(ctx, url, 1)
	must(err)
	defer d.Close()
	const other = "ws_0123456789abcdef"
	var pid int
	check := func(schema, want string) {
		t.Helper()
		must(d.Read(ctx, schema, func(tx Queries) error {
			var got string
			var current int
			err := tx.QueryRow(ctx, "SELECT pg_backend_pid(), capability_id FROM active_capabilities WHERE name='seed'").Scan(&current, &got)
			if err == nil && (got != want || pid != 0 && current != pid) {
				t.Errorf("got %s on %d, want %s on %d", got, current, want, pid)
			}
			pid = current
			return err
		}))
	}
	check("home", "original")
	check(other, "other")
	abort := errors.New("abort")
	update := func(tx Queries) error {
		_, err := tx.Exec(ctx, "UPDATE active_capabilities SET capability_id='changed'")
		return err
	}
	if err := d.Write(ctx, "home", func(tx Queries) error {
		if err := update(tx); err != nil {
			return err
		}
		return abort
	}); !errors.Is(err, abort) {
		t.Fatal(err)
	}
	check("home", "original")
	if err := d.Read(ctx, other, update); err == nil {
		t.Fatal("read accepted write")
	}
	first, err := pgx.Connect(ctx, url)
	must(err)
	defer first.Close(ctx)
	_, err = first.Exec(ctx, "BEGIN; SELECT pg_advisory_xact_lock(hashtextextended('faraday:home',0)); UPDATE home.active_capabilities SET capability_id='first'")
	must(err)
	must(d.Write(ctx, other, update))
	done := make(chan error, 1)
	go func() {
		done <- d.Write(ctx, "home", func(tx Queries) error {
			var got string
			if err := tx.QueryRow(ctx, "SELECT capability_id FROM active_capabilities").Scan(&got); err != nil {
				return err
			}
			if got != "first" {
				return errors.New("stale write snapshot")
			}
			return update(tx)
		})
	}()
	// Release the first transaction only once the second session is queued.
	for {
		var blocked bool
		must(first.QueryRow(ctx, "SELECT pg_backend_pid() = ANY(pg_blocking_pids($1))", pid).Scan(&blocked))
		if blocked {
			break
		}
		select {
		case err := <-done:
			t.Fatalf("writer bypassed lock: %v", err)
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		case <-time.After(10 * time.Millisecond):
		}
	}
	_, err = first.Exec(ctx, "COMMIT")
	must(err)
	must(<-done)
	check("home", "changed")
	check(other, "changed")
}

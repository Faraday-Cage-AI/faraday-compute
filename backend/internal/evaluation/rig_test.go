package evaluation

import (
	"context"
	"fmt"
	neturl "net/url"
	"os"
	"os/exec"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// The store tests need PostgreSQL (FARADAY_TEST_DATABASE_URL) and python3 with
// psycopg, because the schema comes from the Python migrations. The first test
// migrates a template database and every test copies it. Without a database
// URL they skip; the parity tests do not need one.

var (
	templateOnce sync.Once
	templateName string
	templateErr  error
	dbCounter    atomic.Int64
)

func TestMain(m *testing.M) {
	code := m.Run()
	if err := dropTemplate(); err != nil {
		fmt.Fprintln(os.Stderr, "drop template database:", err)
		code = 1
	}
	os.Exit(code)
}

func dropTemplate() error {
	base := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if base == "" || templateName == "" {
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	c, err := pgx.Connect(ctx, base)
	if err != nil {
		return err
	}
	defer c.Close(ctx)
	_, err = c.Exec(ctx, "DROP DATABASE IF EXISTS "+pgx.Identifier{templateName}.Sanitize()+" WITH (FORCE)")
	return err
}

func withDatabase(t *testing.T, base, name string) string {
	t.Helper()
	u, err := neturl.Parse(base)
	if err != nil {
		t.Fatal(err)
	}
	u.Path = "/" + name
	q := u.Query()
	q.Del("dbname")
	u.RawQuery = q.Encode()
	return u.String()
}

func newDB(t *testing.T) *database.DB {
	t.Helper()
	base := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if base == "" {
		t.Skip("set FARADAY_TEST_DATABASE_URL for integration tests")
	}
	ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	admin, err := pgx.Connect(ctx, base)
	if err != nil {
		t.Fatal(err)
	}
	defer admin.Close(context.Background())
	templateOnce.Do(func() {
		templateName = fmt.Sprintf("faraday_evaluation_tmpl_%d", time.Now().UnixNano())
		if _, templateErr = admin.Exec(ctx, "CREATE DATABASE "+pgx.Identifier{templateName}.Sanitize()); templateErr != nil {
			return
		}
		cmd := exec.CommandContext(ctx, "python3", "../database/fixture.py", "upgrade")
		cmd.Env = append(os.Environ(), "FIXTURE_DATABASE_URL="+withDatabase(t, base, templateName))
		if out, err := cmd.CombinedOutput(); err != nil {
			templateErr = fmt.Errorf("migrate: %w: %s", err, out)
		}
	})
	if templateErr != nil {
		t.Fatal(templateErr)
	}
	name := fmt.Sprintf("faraday_evaluation_%d_%d", time.Now().UnixNano(), dbCounter.Add(1))
	quoted := pgx.Identifier{name}.Sanitize()
	if _, err := admin.Exec(ctx, "CREATE DATABASE "+quoted+" TEMPLATE "+pgx.Identifier{templateName}.Sanitize()); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		c, err := pgx.Connect(context.Background(), base)
		if err != nil {
			t.Error(err)
			return
		}
		defer c.Close(context.Background())
		if _, err := c.Exec(context.Background(), "DROP DATABASE "+quoted+" WITH (FORCE)"); err != nil {
			t.Error(err)
		}
	})
	db, err := database.Open(ctx, withDatabase(t, base, name), 16)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	return db
}

// Package database binds operator transactions to a single workspace.
package database

import (
	"context"
	_ "embed"
	"errors"
	"fmt"
	"os"
	"regexp"
	"strconv"
	"strings"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

type DB struct{ pool *pgxpool.Pool }

func (d *DB) Close() { d.pool.Close() }

// FromEnv allows the probe-only operator to run without a database.
func FromEnv(ctx context.Context) (*DB, error) {
	url, file := os.Getenv("FARADAY_DATABASE_URL"), os.Getenv("FARADAY_DATABASE_URL_FILE")
	if file != "" {
		if url != "" {
			return nil, errors.New("set only one database URL source")
		}
		b, err := os.ReadFile(file)
		if err != nil {
			return nil, err
		}
		url = strings.TrimSpace(string(b))
	} else if url == "" {
		return nil, nil
	}
	size := int64(10)
	if raw, ok := os.LookupEnv("FARADAY_DATABASE_POOL_SIZE"); ok {
		var err error
		size, err = strconv.ParseInt(raw, 10, 32)
		if err != nil || size < 1 {
			return nil, errors.New("invalid FARADAY_DATABASE_POOL_SIZE")
		}
	}
	return Open(ctx, url, int32(size))
}

func Open(ctx context.Context, url string, size int32) (*DB, error) {
	if size < 1 || !(strings.HasPrefix(url, "postgres://") || strings.HasPrefix(url, "postgresql://")) {
		return nil, errors.New("invalid database configuration")
	}
	cfg, err := pgxpool.ParseConfig(url)
	if err != nil {
		return nil, errors.New("invalid database URL")
	}
	for _, host := range strings.Split(cfg.ConnConfig.Host, ",") {
		if strings.Contains(strings.ToLower(host), "-pooler.") {
			return nil, errors.New("use a direct database endpoint")
		}
	}
	for _, fallback := range cfg.ConnConfig.Fallbacks {
		if strings.Contains(strings.ToLower(fallback.Host), "-pooler.") {
			return nil, errors.New("use a direct database endpoint")
		}
	}
	cfg.MaxConns = size
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		return nil, err
	}
	d := &DB{pool}
	if err = d.check(ctx); err != nil {
		pool.Close()
		return nil, err
	}
	return d, nil
}

var schemaPattern = regexp.MustCompile("^(home|control|(ws|tmp)_[0-9a-f]{16})$")

// Queries excludes transaction lifecycle methods. Only use it inside the callback.
type Queries interface {
	Exec(context.Context, string, ...any) (pgconn.CommandTag, error)
	Query(context.Context, string, ...any) (pgx.Rows, error)
	QueryRow(context.Context, string, ...any) pgx.Row
}

func (d *DB) Read(ctx context.Context, schema string, fn func(Queries) error) error {
	return d.transact(ctx, schema, pgx.TxOptions{AccessMode: pgx.ReadOnly, IsoLevel: pgx.RepeatableRead}, fn)
}
func (d *DB) Write(ctx context.Context, schema string, fn func(Queries) error) error {
	// READ COMMITTED gives the first query after the lock a fresh snapshot.
	return d.transact(ctx, schema, pgx.TxOptions{AccessMode: pgx.ReadWrite, IsoLevel: pgx.ReadCommitted}, fn)
}
func (d *DB) transact(ctx context.Context, schema string, opts pgx.TxOptions, fn func(Queries) error) error {
	if !schemaPattern.MatchString(schema) {
		return errors.New("invalid database schema")
	}
	return pgx.BeginTxFunc(ctx, d.pool, opts, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, "SET LOCAL search_path TO "+pgx.Identifier{schema}.Sanitize()+", pg_temp"); err != nil {
			return err
		}
		var valid bool
		if err := tx.QueryRow(ctx, "SELECT current_schema()::text = $1", schema).Scan(&valid); err != nil {
			return err
		}
		if !valid {
			return fmt.Errorf("unavailable schema %s", schema)
		}
		if opts.AccessMode == pgx.ReadWrite {
			if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", "faraday:"+schema); err != nil {
				return err
			}
		}
		return fn(tx)
	})
}

//go:embed ready.sql
var readySQL string

var ErrMigration = errors.New("database schema is not ready. Run faraday db migrate first")

func (d *DB) check(ctx context.Context) error {
	var ready bool
	err := d.pool.QueryRow(ctx, readySQL).Scan(&ready)
	if err != nil {
		var e *pgconn.PgError
		if errors.As(err, &e) && (e.Code == "42P01" || e.Code == "3F000") {
			return ErrMigration
		}
		return err
	}
	if !ready {
		return ErrMigration
	}
	return nil
}

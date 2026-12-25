package compute

import (
	"testing"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

// NewTestDB gives the external lifecycle tests a database from the same
// migrated template the in-package tests use.
func NewTestDB(t *testing.T) *database.DB { return newDB(t) }

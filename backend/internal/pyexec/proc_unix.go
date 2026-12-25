//go:build unix

package pyexec

import (
	"syscall"
	"time"
)

// groupAttr puts the worker in its own process group so that one signal reaches
// it and everything it started.
func groupAttr() *syscall.SysProcAttr { return &syscall.SysProcAttr{Setpgid: true} }

// terminate asks the group to stop, then kills it if it has not exited when the
// grace period ends. exited closes once the leader has been reaped.
func terminate(pid int, grace time.Duration, exited <-chan struct{}) {
	select {
	case <-exited:
		return // The pid may already belong to someone else.
	default:
	}
	_ = syscall.Kill(-pid, syscall.SIGTERM)
	t := time.NewTimer(grace)
	defer t.Stop()
	select {
	case <-exited:
	case <-t.C:
		_ = syscall.Kill(-pid, syscall.SIGKILL)
	}
}

// killGroup removes any process still in the group after the leader is gone.
func killGroup(pid int) { _ = syscall.Kill(-pid, syscall.SIGKILL) }

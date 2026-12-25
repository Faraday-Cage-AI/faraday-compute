package compute

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
)

type call struct {
	stdin string
	args  []string
}

func recorder(answers ...string) (Runner, *[]call) {
	var calls []call
	return func(ctx context.Context, stdin []byte, args ...string) ([]byte, error) {
		calls = append(calls, call{string(stdin), args})
		if len(answers) == 0 {
			return nil, nil
		}
		a := answers[0]
		answers = answers[1:]
		if a == "ERR" {
			return nil, errors.New("kubectl failed")
		}
		return []byte(a), nil
	}, &calls
}

func TestKubectlGetCreateDelete(t *testing.T) {
	run, calls := recorder(`{"metadata":{"name":"j"}}`, "", "created", "")
	k := &Kubectl{Run: run, Namespace: "tenant-ns"}

	raw, err := k.Get(t.Context(), "Job", "j")
	must(t, err)
	if string(raw) != `{"metadata":{"name":"j"}}` {
		t.Fatalf("raw = %s", raw)
	}
	if raw, err := k.Get(t.Context(), "Job", "gone"); err != nil || raw != nil {
		t.Fatalf("absent object = %s %v, want nil", raw, err)
	}
	must(t, k.Create(t.Context(), json.RawMessage(`{"kind":"Job"}`)))
	must(t, k.Delete(t.Context(), "Job", "j", "uid-1"))

	want := [][]string{
		{"get", "job", "j", "-n", "tenant-ns", "--ignore-not-found", "-o", "json"},
		{"get", "job", "gone", "-n", "tenant-ns", "--ignore-not-found", "-o", "json"},
		{"create", "-f", "-", "-n", "tenant-ns", "-o", "name"},
		{"delete", "--raw", "/apis/batch/v1/namespaces/tenant-ns/jobs/j", "-f", "-"},
	}
	for i, w := range want {
		if got := strings.Join((*calls)[i].args, " "); got != strings.Join(w, " ") {
			t.Errorf("call %d = %q, want %q", i, got, strings.Join(w, " "))
		}
	}
	if (*calls)[2].stdin != `{"kind":"Job"}` {
		t.Errorf("create stdin = %q", (*calls)[2].stdin)
	}
	var opts struct {
		Kind          string
		Preconditions map[string]string
	}
	must(t, json.Unmarshal([]byte((*calls)[3].stdin), &opts))
	if opts.Kind != "DeleteOptions" || opts.Preconditions["uid"] != "uid-1" {
		t.Fatalf("delete options = %s: the UID precondition is what stops a replaced object being deleted", (*calls)[3].stdin)
	}
}

func TestKubectlNamespaceAndPods(t *testing.T) {
	run, calls := recorder(`{"metadata":{"name":"ns"}}`, `{"items":[{"metadata":{"name":"p"}}]}`)
	k := &Kubectl{Run: run, Namespace: "tenant-ns"}
	if _, err := k.Get(t.Context(), "Namespace", "tenant-ns"); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join((*calls)[0].args, " "); got != "get namespace tenant-ns --ignore-not-found -o json" {
		t.Fatalf("namespace read = %q: it is cluster-scoped and must not carry -n", got)
	}
	pods, err := k.Pods(t.Context(), "a=b")
	must(t, err)
	if len(pods) != 1 {
		t.Fatalf("pods = %s", pods)
	}
	if _, err := k.Pods(t.Context(), " "); !errors.Is(err, ErrInvalid) {
		t.Fatalf("got %v: an empty selector would list every pod", err)
	}
	if _, err := k.Get(t.Context(), "Pod", "x"); !errors.Is(err, ErrInvalid) {
		t.Fatalf("got %v: unknown kinds are refused", err)
	}
	if err := k.Delete(t.Context(), "PersistentVolumeClaim", "shared", "u"); !errors.Is(err, ErrInvalid) {
		t.Fatalf("got %v: the shared volume is never deleted", err)
	}
}

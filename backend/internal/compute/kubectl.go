package compute

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os/exec"
	"strings"
)

// Runner runs kubectl with the given arguments and standard input.
type Runner func(ctx context.Context, stdin []byte, args ...string) ([]byte, error)

// ExecRunner runs the kubectl binary against one kube context. The context is
// always passed explicitly, so a changed current-context cannot redirect a write.
// Standard error is dropped: it can name customer resources.
func ExecRunner(binary, kubeContext string) Runner {
	return func(ctx context.Context, stdin []byte, args ...string) ([]byte, error) {
		cmd := exec.CommandContext(ctx, binary, append([]string{"--context", kubeContext}, args...)...)
		cmd.Stdin = bytes.NewReader(stdin)
		var out bytes.Buffer
		cmd.Stdout = &out
		if err := cmd.Run(); err != nil {
			var exit *exec.ExitError
			if errors.As(err, &exit) {
				return nil, fmt.Errorf("kubectl %s failed with exit code %d", args[0], exit.ExitCode())
			}
			return nil, fmt.Errorf("%w: kubectl did not run", ErrUnreachable)
		}
		return out.Bytes(), nil
	}
}

// Kubectl implements KubeAPI with kubectl, as the Python operator does.
type Kubectl struct {
	Run       Runner
	Namespace string
}

// kubectl names and REST paths of the kinds the lifecycle touches.
var kubeKinds = map[string]struct{ resource, group, plural string }{
	"Job":                   {"job", "/apis/batch/v1", "jobs"},
	"ConfigMap":             {"configmap", "/api/v1", "configmaps"},
	"Secret":                {"secret", "/api/v1", "secrets"},
	"Service":               {"service", "/api/v1", "services"},
	"NetworkPolicy":         {"networkpolicy", "/apis/networking.k8s.io/v1", "networkpolicies"},
	"PersistentVolumeClaim": {"pvc", "/api/v1", "persistentvolumeclaims"},
}

func (k *Kubectl) Get(ctx context.Context, kind, name string) (json.RawMessage, error) {
	args := []string{"get", "namespace", name, "--ignore-not-found", "-o", "json"}
	if kind != "Namespace" {
		spec, ok := kubeKinds[kind]
		if !ok {
			return nil, fmt.Errorf("%w: unsupported kind %q", ErrInvalid, kind)
		}
		args = []string{"get", spec.resource, name, "-n", k.Namespace, "--ignore-not-found", "-o", "json"}
	}
	out, err := k.Run(ctx, nil, args...)
	if err != nil || len(bytes.TrimSpace(out)) == 0 {
		return nil, err
	}
	return out, nil
}

func (k *Kubectl) Create(ctx context.Context, manifest json.RawMessage) error {
	_, err := k.Run(ctx, manifest, "create", "-f", "-", "-n", k.Namespace, "-o", "name")
	return err
}

// Delete uses the API's UID precondition: `kubectl delete` itself cannot
// express it, so the request goes through --raw.
func (k *Kubectl) Delete(ctx context.Context, kind, name, uid string) error {
	spec, ok := kubeKinds[kind]
	if !ok || kind == "PersistentVolumeClaim" {
		return fmt.Errorf("%w: cannot delete kind %q", ErrInvalid, kind)
	}
	body, err := json.Marshal(map[string]any{
		"apiVersion":        "v1",
		"kind":              "DeleteOptions",
		"propagationPolicy": "Foreground",
		"preconditions":     map[string]string{"uid": uid},
	})
	if err != nil {
		return err
	}
	path := fmt.Sprintf("%s/namespaces/%s/%s/%s", spec.group, k.Namespace, spec.plural, name)
	_, err = k.Run(ctx, body, "delete", "--raw", path, "-f", "-")
	return err
}

func (k *Kubectl) Pods(ctx context.Context, selector string) ([]json.RawMessage, error) {
	if strings.TrimSpace(selector) == "" {
		return nil, fmt.Errorf("%w: a pod listing needs a selector", ErrInvalid)
	}
	out, err := k.Run(ctx, nil, "get", "pods", "-n", k.Namespace, "-l", selector, "-o", "json")
	if err != nil {
		return nil, err
	}
	var list struct {
		Items []json.RawMessage `json:"items"`
	}
	if err := json.Unmarshal(out, &list); err != nil {
		return nil, err
	}
	return list.Items, nil
}

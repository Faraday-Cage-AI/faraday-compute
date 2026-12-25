package main

import (
	"net/http/httptest"
	"os/exec"
	"strings"
	"testing"
)

func TestMCPClient(t *testing.T) {
	f, up := readyFixture(t, okReply)
	if err := f.a.bootstrap(t.Context()); err != nil {
		t.Fatal(err)
	}
	f.a.dataDir = t.TempDir()
	store := f.a.sources(workspace{"home", "home", "demo"})
	metadata := object{"spec": object{"name": "inventory"}, "counts": object{"train": jsonNumber(1)}}
	files := map[string][]byte{"train.sft.jsonl": []byte("{}\n")}
	if _, err := store.save("datasets", metadata, files); err != nil {
		t.Fatal(err)
	}
	_, scoped := f.application(t, "5.00", "")
	cmd := exec.CommandContext(t.Context(), "python3", "testdata/mcp_client.py", f.url, f.token, scoped)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("%v: %s", err, out)
	}
	if up.calls.Load() != 1 {
		t.Fatalf("expected one provider call, got %d", up.calls.Load())
	}
	f.settled(t, 1)
}

func TestMCPInventoryPages(t *testing.T) {
	a, call := budgetAPI(t)
	if err := a.bootstrap(t.Context()); err != nil {
		t.Fatal(err)
	}
	a.dataDir = t.TempDir()
	store := a.sources(workspace{"home", "home", "demo"})
	saveSnapshot(t, store, "{}\n")
	const path = "/v1/data/workspace"
	first := obj(call("GET", path, "", 200))
	id := str(obj(call("POST", "/v1/workspaces", `{"name":"Research Lab"}`, 201))["id"])
	child := obj(call("GET", "/w/"+id+path, "", 200))
	if first["workspace_name"] != "demo" || child["workspace_name"] != "Research Lab" || child["tenant"] != id || child["total"] != float64(0) {
		t.Fatal(first, child)
	}
	pin := str(first["inventory"])
	if len(pin) != 64 {
		t.Fatal(first)
	}
	saveSnapshot(t, store, "{\"changed\":true}\n")
	call("GET", path+"?inventory="+pin, "", 409)
	page := obj(call("GET", path+"?limit=1", "", 200))
	if page["truncated"] != true || page["next_offset"] != float64(1) {
		t.Fatal(page)
	}
	filtered := obj(call("GET", path+"?kind=datasets&inventory="+str(page["inventory"]), "", 200))
	if filtered["total"] != float64(0) {
		t.Fatal(filtered)
	}
	call("GET", path+"?limit=0", "", 422)
	call("GET", path+"?offset=9223372036854775807", "", 200)
}

func TestMCPRecipeValidation(t *testing.T) {
	for _, body := range []string{
		`{"task":"compare","left":"A","right":"a"}`,
		`{"task":"order_release","count":2}`,
		`{"task":"order_release","seed":-1}`,
		`{"task":"order_release","offset":9999,"count":3}`,
		`{"task":"order_release","pairs":1}`,
		`{"task":"order_release","left":"Other"}`,
		`{"task":"compare","left":"secret","right":"B","input_format":"json"}`,
		`{"task":"extract","left":"A","right":"B","input_format":"json"}`,
		`{"task":"compare","left":"A","right":"B","unknown":"private-input"}`,
	} {
		r := httptest.NewRequest("POST", "/v1/data/synthetic-examples", strings.NewReader(body))
		r.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		syntheticPreview(w, r)
		if w.Code != 422 || strings.Contains(w.Body.String(), "private-input") {
			t.Fatalf("unsafe validation: %d %s", w.Code, w.Body.String())
		}
	}
}

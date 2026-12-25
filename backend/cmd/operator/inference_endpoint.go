package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"math/big"
	"net/url"
	"os"
	"regexp"
	"strings"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// Registered inference destinations. Only the operator CLI adds one, so every
// request resolves its destination from a verified stored configuration and
// never from the caller. The rules here are the provider presets and endpoint
// contract of provider_config.py, learning_models.Target and
// inference_models.InferenceEndpoint, checked again at every dispatch so a
// tightened policy applies to endpoints registered earlier.

type providerPreset struct {
	baseURL, apiKeyEnv, limitParameter string
}

var providerPresets = map[string]providerPreset{
	"openai":    {"https://api.openai.com/v1", "OPENAI_API_KEY", "max_completion_tokens"},
	"anthropic": {"https://api.anthropic.com/v1", "ANTHROPIC_API_KEY", "max_tokens"},
	"gemini":    {"https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", "max_completion_tokens"},
	"river":     {"https://api.river.ai/v1", "RIVER_API_KEY", "max_tokens"},
	"together":  {"https://api.together.ai/v1", "TOGETHER_API_KEY", "max_tokens"},
	"fireworks": {"https://api.fireworks.ai/inference/v1", "FIREWORKS_API_KEY", "max_tokens"},
	"baseten":   {"https://inference.baseten.co/v1", "BASETEN_API_KEY", "max_tokens"},
	"bedrock":   {"", "AWS_BEARER_TOKEN_BEDROCK", "max_completion_tokens"},
	"custom":    {"", "", "max_tokens"},
}

var frontierText = map[string]bool{"openai": true, "anthropic": true, "gemini": true, "river": true}

var bedrockURL = regexp.MustCompile(`^https://bedrock-runtime\.[a-z]{2}-[a-z]+-\d\.amazonaws\.com/openai/v1$`)

type endpointLimits struct {
	MaxRequests    int `json:"max_requests"`
	MaxConcurrency int `json:"max_concurrency"`
	MaxInputChars  int `json:"max_input_chars"`
	MaxOutputToks  int `json:"max_output_tokens"`
	TimeoutSeconds int `json:"timeout_seconds"`
}

type endpointPricing struct {
	Input  json.Number  `json:"input_usd_per_million"`
	Output json.Number  `json:"output_usd_per_million"`
	Cached *json.Number `json:"cached_input_usd_per_million"`
}

// endpointConfig is the stored InferenceEndpoint. Numbers stay exact text.
type endpointConfig struct {
	Name                     string           `json:"name"`
	BaseURL                  string           `json:"base_url"`
	Model                    string           `json:"model"`
	ModelRevision            string           `json:"model_revision"`
	APIKeyEnv                *string          `json:"api_key_env"`
	Provider                 string           `json:"provider"`
	CompletionLimitParameter string           `json:"completion_limit_parameter"`
	Temperature              *json.Number     `json:"temperature"`
	ReasoningEffort          *string          `json:"reasoning_effort"`
	Trace                    json.RawMessage  `json:"trace"`
	ShipmentPolicy           json.RawMessage  `json:"shipment_policy"`
	Budget                   *string          `json:"budget"`
	AWS                      json.RawMessage  `json:"aws"`
	DataPolicyRef            string           `json:"data_policy_ref"`
	Limits                   endpointLimits   `json:"limits"`
	Pricing                  *endpointPricing `json:"pricing"`
	ToolCalling              string           `json:"tool_calling"`
	ChatTemplateRef          *string          `json:"chat_template_ref"`
	ChatTemplateSHA256       *string          `json:"chat_template_sha256"`
}

func present(raw json.RawMessage) bool {
	s := bytes.TrimSpace(raw)
	return len(s) > 0 && !bytes.Equal(s, []byte("null"))
}

// policyFault is the first reason a stored configuration no longer meets the
// endpoint contract, or "".
func (c endpointConfig) policyFault() string {
	if c.Name == "" || c.Model == "" || c.ModelRevision == "" || c.DataPolicyRef == "" {
		return "required fields are missing"
	}
	u, err := url.Parse(c.BaseURL)
	if err != nil || u.Scheme != "http" && u.Scheme != "https" || u.Hostname() == "" ||
		u.User != nil || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" || strings.Contains(c.BaseURL, "#") ||
		strings.HasSuffix(c.BaseURL, "/") {
		return "use an explicit HTTP(S) endpoint without credentials, query or fragment"
	}
	preset, known := providerPresets[c.Provider]
	if !known {
		return "unknown provider"
	}
	switch c.Provider {
	case "custom":
	case "bedrock":
		if !bedrockURL.MatchString(c.BaseURL) {
			return "provider preset must use its documented HTTPS endpoint"
		}
	default:
		if c.BaseURL != preset.baseURL {
			return "provider preset must use its documented HTTPS endpoint"
		}
	}
	if c.ReasoningEffort != nil {
		switch c.Provider {
		case "openai", "gemini", "river", "custom":
		default:
			return "this preset does not support an explicit reasoning effort"
		}
	}
	if c.Provider == "river" && c.CompletionLimitParameter != "max_tokens" {
		return "River requires max_tokens"
	}
	if c.CompletionLimitParameter != "max_tokens" && c.CompletionLimitParameter != "max_completion_tokens" {
		return "unknown completion limit parameter"
	}
	l := c.Limits
	if l.MaxRequests < 1 || l.MaxRequests > 10000 || l.MaxConcurrency < 1 || l.MaxConcurrency > 8 ||
		l.MaxInputChars < 1 || l.MaxInputChars > 128000 || l.MaxOutputToks < 1 || l.MaxOutputToks > 8192 ||
		l.TimeoutSeconds < 1 || l.TimeoutSeconds > 120 {
		return "limits are outside the supported range"
	}
	if c.ToolCalling != "disabled" && c.ToolCalling != "native" {
		return "unknown tool calling mode"
	}
	if c.ToolCalling == "native" && (frontierText[c.Provider] || c.ChatTemplateRef == nil || *c.ChatTemplateRef == "") {
		return "native tools are not supported for this endpoint"
	}
	if c.APIKeyEnv == nil || *c.APIKeyEnv == "" {
		return "choose a credential variable name"
	}
	return ""
}

// onPython reports why this operator leaves an endpoint to the Python one:
// hosted AWS routes, per-request trace capture and managed GPU sessions need
// the AWS clients, the trace client and the controller that Go does not have.
func (c endpointConfig) onPython() string {
	switch {
	case present(c.AWS):
		return "AWS IAM endpoints"
	case present(c.Trace):
		return "endpoints with a trace policy"
	case present(c.ShipmentPolicy):
		// Do not skip the complete-response check, even for an unknown policy version.
		return "endpoints with a shipment policy"
	}
	return ""
}

// endpointProfile is one verified registered endpoint and what it has used.
type endpointProfile struct {
	cfg       endpointConfig
	raw       *omap // the stored configuration, in stored order
	digest    string
	createdAt string
	enabled   bool

	definition *budget.Definition // set when usage was not read
	budget     *budget.Summary    // set when usage was read

	used, pending, remaining int64
	credentialConfigured     bool

	// unavailable is the listing view of an endpoint whose ledger is damaged.
	unavailable bool
}

var errIntegrity = conflictText("Endpoint configuration failed its integrity check")

// budgetConfig is the bound budget's configuration whichever way it was read.
func (p *endpointProfile) budgetConfig() *budget.Config {
	switch {
	case p.budget != nil:
		return &p.budget.Config
	case p.definition != nil:
		return &p.definition.Config
	}
	return nil
}

func (p *endpointProfile) budgetDigest() string {
	switch {
	case p.budget != nil:
		return p.budget.Digest
	case p.definition != nil:
		return p.definition.Digest
	}
	return ""
}

func (p *endpointProfile) budgetEnabled() bool {
	switch {
	case p.budget != nil:
		return p.budget.Enabled
	case p.definition != nil:
		return p.definition.Enabled
	}
	return false
}

// readEndpoint is InferenceService._describe. With usage it counts requests and
// reads the budget summary; without, only the verified definition, which the
// preflight and the admission both re-read under their own locks.
func readEndpoint(ctx context.Context, q database.Queries, name string, usage, listing bool) (*endpointProfile, error) {
	var enabled int64
	var body string
	if err := q.QueryRow(ctx, "SELECT enabled,body FROM inference_endpoints WHERE name=$1", name).Scan(&enabled, &body); err != nil {
		return nil, err
	}
	return describeEndpoint(ctx, q, name, enabled != 0, body, usage, listing)
}

func describeEndpoint(ctx context.Context, q database.Queries, name string, enabled bool, body string, usage, listing bool) (*endpointProfile, error) {
	tree, err := looseJSON([]byte(body))
	stored, ok := tree.(*omap)
	if err != nil || !ok {
		return nil, errIntegrity
	}
	rawConfig, _ := stored.get("config")
	configTree, ok := rawConfig.(*omap)
	if !ok {
		return nil, errIntegrity
	}
	digest, _ := stored.get("digest")
	created, _ := stored.get("created_at")
	p := &endpointProfile{raw: configTree, enabled: enabled}
	p.digest, _ = digest.(string)
	p.createdAt, _ = created.(string)
	dec := json.NewDecoder(strings.NewReader(pyDumps(configTree)))
	dec.UseNumber()
	if dec.Decode(&p.cfg) != nil || p.cfg.Name != name || contentDigest(configTree) != p.digest {
		return nil, errIntegrity
	}
	switch {
	case !usage:
		def, err := bindingDefinition(ctx, q, name)
		if err != nil {
			return nil, err
		}
		p.definition = def
	default:
		sum, err := budgetLedger.ForEndpoint(ctx, q, name)
		var broken *budget.Conflict
		if err != nil && listing && (errors.As(err, &broken) || errors.Is(err, budget.ErrNotFound)) {
			// Studio restores the whole workspace from this list. Keep verified
			// endpoint identities visible without suggesting a replacement budget
			// or letting one damaged ledger disable unrelated endpoints.
			p.unavailable = true
			return p, nil
		}
		if err != nil {
			return nil, err
		}
		p.budget = sum
	}
	if bound := p.budgetConfig(); p.cfg.Budget != nil && (bound == nil || *p.cfg.Budget != bound.Name) {
		return nil, conflictText("Endpoint budget binding failed its integrity check")
	}
	if !usage {
		return p, nil
	}
	if err := q.QueryRow(ctx, "SELECT COUNT(*),COUNT(*) FILTER (WHERE status='pending') FROM inference_requests WHERE endpoint=$1", name).
		Scan(&p.used, &p.pending); err != nil {
		return nil, err
	}
	p.remaining = max(0, int64(p.cfg.Limits.MaxRequests)-p.used)
	p.credentialConfigured = os.Getenv(deref(p.cfg.APIKeyEnv)) != ""
	return p, nil
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// bindingDefinition is for_endpoint(usage=False): the bound budget's verified
// definition, or nil when the endpoint has none.
func bindingDefinition(ctx context.Context, q database.Queries, endpoint string) (*budget.Definition, error) {
	var name string
	err := q.QueryRow(ctx, "SELECT budget FROM inference_budget_bindings WHERE endpoint=$1", endpoint).Scan(&name)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	def, err := budget.ReadDefinition(ctx, q, name)
	if err != nil {
		return nil, err
	}
	return &def, nil
}

// render is the JSON the operator returns for an endpoint.
func (p *endpointProfile) render() object {
	out := object{
		"config":     canonical(p.raw),
		"digest":     p.digest,
		"created_at": p.createdAt,
		"enabled":    p.enabled,
	}
	if p.unavailable {
		out["budget"] = nil
		out["funded_requests"] = 0
		out["funding_limit"] = "unavailable"
		return out
	}
	switch {
	case p.budget != nil:
		out["budget"] = p.budget
	case p.definition != nil:
		out["budget"] = p.definition
	default:
		out["budget"] = nil
	}
	out["requests_used"] = p.used
	out["pending"] = p.pending
	out["requests_remaining"] = p.remaining
	if present(p.cfg.AWS) {
		out["credential_configured"] = nil // an API key does not apply to AWS endpoints
	} else {
		out["credential_configured"] = p.credentialConfigured
	}
	return out
}

// fundingPreview is FundingPreview: how many requests the endpoint's budget,
// project and the workspace month can still pay for. It never authorizes a
// dispatch.
type fundingPreview struct {
	loaded    bool
	workspace *int64
	projects  map[string]int64
	failed    bool
}

func (f *fundingPreview) limits(ctx context.Context, q database.Queries) {
	if f.loaded {
		return
	}
	f.loaded = true
	w, projects, err := monthlyBudget.CurrentLimits(ctx, q)
	if err != nil {
		// Keep the rest of Studio usable for recovery. Never fall back to a
		// larger allowance when monthly accounting is incomplete.
		f.failed = true
		return
	}
	f.workspace, f.projects = w, projects
}

func (f *fundingPreview) describe(ctx context.Context, q database.Queries, p *endpointProfile, out object) {
	if p.budget == nil || p.unavailable {
		return
	}
	f.limits(ctx, q)
	if f.failed {
		out["funded_requests"] = 0
		out["funding_limit"] = "unavailable"
		return
	}
	cfg := p.budget.Config
	hold, _ := budget.ParseUSD(cfg.ReservePerRequestUSD)
	balance := p.budget.Available
	scope := "shared"
	if f.workspace != nil {
		project, ok := f.projects[cfg.Project]
		if !ok {
			project = *f.workspace
		}
		monthly := min(*f.workspace, project)
		out["monthly_available_usd"] = budget.Dollars(monthly)
		if monthly <= balance {
			scope = "workspace"
			if project < *f.workspace {
				scope = "project"
			}
			balance = monthly
		}
	}
	affordable := balance / hold.Micro
	if p.remaining <= affordable {
		affordable, scope = p.remaining, "endpoint"
	}
	out["funded_requests"] = affordable
	out["funding_limit"] = scope
}

// rationalOf reads a price as an exact fraction.
func rationalOf(n json.Number) *big.Rat {
	r, ok := new(big.Rat).SetString(string(n))
	if !ok {
		return new(big.Rat)
	}
	return r
}

// tokenText is a response's reply text after the Bedrock GPT-OSS reasoning
// prefix is removed (completion_text.py).
type completionText struct {
	phase   string
	pending string
}

func newCompletionText(c endpointConfig) *completionText {
	enabled := c.Provider == "bedrock" && (c.Model == "openai.gpt-oss-20b-1:0" || c.Model == "openai.gpt-oss-120b-1:0")
	t := &completionText{phase: "answer"}
	if enabled {
		t.phase = "prefix"
	}
	return t
}

const reasoningOpen, reasoningClose = "<reasoning>", "</reasoning>"

func (t *completionText) feed(text string) string {
	if t.phase == "answer" {
		return text
	}
	text = t.pending + text
	if t.phase == "prefix" {
		candidate := strings.TrimLeftFunc(text, pyIsSpace)
		if strings.HasPrefix(reasoningOpen, candidate) {
			t.pending = text
			return ""
		}
		if !strings.HasPrefix(candidate, reasoningOpen) {
			t.phase, t.pending = "answer", ""
			return text
		}
		t.phase = "reasoning"
		text = candidate[len(reasoningOpen):]
	}
	if end := strings.Index(text, reasoningClose); end >= 0 {
		t.phase, t.pending = "answer", ""
		return text[end+len(reasoningClose):]
	}
	// Discard reasoning immediately; retain only a possible split closing tag.
	keep := len(reasoningClose) - 1
	if len(text) > keep {
		text = text[len(text)-keep:]
	}
	t.pending = text
	return ""
}

func (t *completionText) finish() (string, error) {
	if t.phase == "reasoning" || t.phase == "prefix" && strings.TrimFunc(t.pending, pyIsSpace) != "" {
		return "", errors.New("Incomplete Bedrock reasoning prefix")
	}
	text := t.pending
	t.pending, t.phase = "", "answer"
	return text, nil
}

func (c endpointConfig) normalize(text string) (string, error) {
	t := newCompletionText(c)
	head := t.feed(text)
	tail, err := t.finish()
	return head + tail, err
}

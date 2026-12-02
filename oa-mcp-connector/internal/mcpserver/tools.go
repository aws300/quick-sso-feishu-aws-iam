package mcpserver

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"regexp"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oa"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oauth"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
)

// Tool design (design document 8.1): few tools, each one complete business
// action; read tools carry readOnlyHint (Quick treats every other tool as a
// write and asks by default); schemas use a root "required" array (Quick
// validates them as JSON Schema draft 7 or later).

type tools struct {
	as  *oauth.Service
	oa  oa.Backend
	kv  store.KV
	log *slog.Logger
}

type toolFunc func(ctx context.Context, u oa.User, args json.RawMessage) (summary string, data any, err error)

type toolDef struct {
	name, title, desc string
	scope             string // oa.read or oa.write
	readOnly          bool
	idempotent        bool
	schema            map[string]any
	run               toolFunc
}

func obj(required []string, props map[string]any) map[string]any {
	s := map[string]any{"type": "object", "properties": props, "additionalProperties": false}
	if len(required) > 0 {
		s["required"] = required
	}
	return s
}

func str(desc string, extra ...any) map[string]any {
	m := map[string]any{"type": "string", "description": desc}
	for i := 0; i+1 < len(extra); i += 2 {
		m[extra[i].(string)] = extra[i+1]
	}
	return m
}

var dateRe = regexp.MustCompile(`^\d{4}-\d{2}-\d{2}$`)

func (t *tools) defs() []toolDef {
	date := func(d string) map[string]any { return str(d, "pattern", `^\d{4}-\d{2}-\d{2}$`) }
	idem := str("Optional. The same key within 10 minutes returns the first result instead of acting twice.",
		"maxLength", 100)
	return []toolDef{
		{name: "oa_whoami", title: "Who am I in the OA", scope: "oa.read", readOnly: true,
			desc:   "Shows the signed-in user as the OA sees them (identity from the company sign-in).",
			schema: obj(nil, map[string]any{}), run: t.whoami},
		{name: "oa_list_todos", title: "List my OA to-dos", scope: "oa.read", readOnly: true,
			desc: "Lists the OA processes waiting for the current user (approvals to do), newest first. " +
				"Use next_cursor to page.",
			schema: obj(nil, map[string]any{
				"status":    str("pending (default), approved, rejected or all", "enum", []string{"pending", "approved", "rejected", "all"}),
				"page_size": map[string]any{"type": "integer", "minimum": 1, "maximum": 50, "description": "Default 20"},
				"cursor":    str("next_cursor of the previous page"),
			}), run: t.listTodos},
		{name: "oa_get_flow", title: "Get an OA process", scope: "oa.read", readOnly: true,
			desc:   "Returns one OA process: form fields and the approval trail.",
			schema: obj([]string{"flow_id"}, map[string]any{"flow_id": str("Process ID from oa_list_todos or oa_search_flows", "maxLength", 64)}),
			run:    t.getFlow},
		{name: "oa_search_flows", title: "Search OA processes", scope: "oa.read", readOnly: true,
			desc: "Searches the OA processes the user can see by keyword (title, applicant, type) and creation date.",
			schema: obj(nil, map[string]any{
				"keyword": str("Words to look for", "maxLength", 100),
				"from":    date("Created on or after, YYYY-MM-DD"),
				"to":      date("Created on or before, YYYY-MM-DD"),
			}), run: t.searchFlows},
		{name: "oa_search_contacts", title: "Search the OA directory", scope: "oa.read", readOnly: true,
			desc:   "Finds colleagues by name, department, email or employee ID.",
			schema: obj([]string{"query"}, map[string]any{"query": str("Name, department, email or employee ID", "minLength", 1, "maxLength", 100)}),
			run:    t.searchContacts},
		{name: "oa_approve", title: "Approve or reject an OA process", scope: "oa.write", idempotent: true,
			desc: "Approves, rejects or transfers an OA process waiting for the current user. Before calling, " +
				"repeat the process title and the comment to the user and wait for confirmation.",
			schema: obj([]string{"flow_id", "action"}, map[string]any{
				"flow_id":         str("Process ID", "maxLength", 64),
				"action":          str("approve, reject or transfer", "enum", []string{"approve", "reject", "transfer"}),
				"comment":         str("Approval comment", "maxLength", 500),
				"transfer_to":     str("Employee ID to transfer to; required when action is transfer", "maxLength", 64),
				"idempotency_key": idem,
			}), run: t.approve},
		{name: "oa_create_leave", title: "Request leave in the OA", scope: "oa.write", idempotent: true,
			desc: "Files a leave request for the current user. Confirm the dates and type with the user first.",
			schema: obj([]string{"type", "start", "end"}, map[string]any{
				"type":            str("Leave type", "enum", []string{"annual", "sick", "personal", "other"}),
				"start":           date("First day, YYYY-MM-DD"),
				"end":             date("Last day, YYYY-MM-DD"),
				"reason":          str("Reason", "maxLength", 500),
				"idempotency_key": idem,
			}), run: t.createLeave},
	}
}

// register adds the tools the principal's scopes allow.
func (t *tools) register(srv *mcp.Server, p *oauth.Principal) {
	if p == nil {
		return
	}
	for _, d := range t.defs() {
		if !p.HasScope(d.scope) {
			continue
		}
		d := d
		ann := &mcp.ToolAnnotations{Title: d.title, ReadOnlyHint: d.readOnly, IdempotentHint: d.idempotent || d.readOnly}
		if !d.readOnly {
			f := false
			ann.DestructiveHint = &f
		}
		open := false
		ann.OpenWorldHint = &open
		srv.AddTool(&mcp.Tool{Name: d.name, Title: d.title, Description: d.desc, InputSchema: d.schema, Annotations: ann},
			func(ctx context.Context, req *mcp.CallToolRequest) (*mcp.CallToolResult, error) {
				return t.call(ctx, p, d, req.Params.Arguments), nil
			})
	}
}

func (t *tools) user(p *oauth.Principal) oa.User {
	return oa.User{Subject: p.Subject, Email: p.Email, Name: p.Name,
		UpstreamToken: func(ctx context.Context) (string, error) { return t.as.UpstreamToken(ctx, p.Subject) }}
}

func textResult(isErr bool, text string, data any) *mcp.CallToolResult {
	r := &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: text}}, IsError: isErr}
	if data != nil {
		r.StructuredContent = data
	}
	return r
}

// call runs one tool: arguments, idempotency, the backend, error mapping and
// the audit line (who, which tool, outcome, time; never tokens or bodies).
func (t *tools) call(ctx context.Context, p *oauth.Principal, d toolDef, args json.RawMessage) *mcp.CallToolResult {
	start := time.Now()
	if len(bytes.TrimSpace(args)) == 0 || string(bytes.TrimSpace(args)) == "null" {
		args = json.RawMessage(`{}`)
	}
	var key string
	if d.idempotent {
		var k struct {
			Key string `json:"idempotency_key"`
		}
		_ = json.Unmarshal(args, &k)
		key = k.Key
	}
	res := t.runIdempotent(ctx, p, d, key, args)
	t.log.Info("tool call", "event", "tool_call", "sub", p.Subject, "tool", d.name, "ok", !res.IsError,
		"ms", time.Since(start).Milliseconds())
	return res
}

func (t *tools) runIdempotent(ctx context.Context, p *oauth.Principal, d toolDef, key string, args json.RawMessage) *mcp.CallToolResult {
	if key == "" {
		return t.run(ctx, p, d, args)
	}
	ik := "idem#" + p.Subject + "#" + d.name + "#" + key
	first, err := t.kv.SetNX(ctx, ik, []byte("pending"), 10*time.Minute)
	if err != nil {
		return textResult(true, "Temporary error, try again.", nil)
	}
	if !first {
		b, err := t.kv.Get(ctx, ik)
		if err != nil || string(b) == "pending" {
			return textResult(true, "The same request (idempotency_key) is still running or just failed; wait and retry.", nil)
		}
		var prev mcp.CallToolResult
		if json.Unmarshal(b, &prev) == nil {
			prev.Content = append([]mcp.Content{&mcp.TextContent{Text: "(Already done, same idempotency_key.)"}}, prev.Content...)
			return &prev
		}
	}
	res := t.run(ctx, p, d, args)
	if res.IsError {
		_ = t.kv.Delete(ctx, ik)
		return res
	}
	if b, err := json.Marshal(res); err == nil {
		_ = t.kv.Set(ctx, ik, b, 10*time.Minute)
	}
	return res
}

func (t *tools) run(ctx context.Context, p *oauth.Principal, d toolDef, args json.RawMessage) *mcp.CallToolResult {
	summary, data, err := d.run(ctx, t.user(p), args)
	var oe *oa.Error
	switch {
	case err == nil:
		return textResult(false, summary, data)
	case errors.Is(err, oauth.ErrReauth), errors.Is(err, oa.ErrReauth):
		if errors.Is(err, oa.ErrReauth) {
			t.as.RevokeSubject(ctx, p.Subject)
		}
		return textResult(true, "Your OA authorization has expired. Sign in again to this connector in "+
			firstNonEmpty(t.as.ClientName(p.ClientID), "your assistant")+".", nil)
	case errors.Is(err, oa.ErrNotFound):
		return textResult(true, "Not found, or you have no access to it.", nil)
	case errors.Is(err, oa.ErrInvalid), errors.Is(err, errArgs):
		return textResult(true, err.Error(), nil)
	case errors.As(err, &oe):
		return textResult(true, oe.Error(), nil)
	default:
		t.log.Error("tool failed", "tool", d.name, "sub", p.Subject, "err", err.Error())
		return textResult(true, "The OA could not be reached. Try again later.", nil)
	}
}

// ---------------------------------------------------------------- arguments

var errArgs = errors.New("invalid arguments")

func decode(args json.RawMessage, v any) error {
	dec := json.NewDecoder(bytes.NewReader(args))
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		return fmt.Errorf("%w: %v", errArgs, err)
	}
	return nil
}

func need(name, v string, max int) error {
	if strings.TrimSpace(v) == "" {
		return fmt.Errorf("%w: %s is required", errArgs, name)
	}
	if len(v) > max {
		return fmt.Errorf("%w: %s is longer than %d", errArgs, name, max)
	}
	return nil
}

func optDate(name, v string) error {
	if v != "" && !dateRe.MatchString(v) {
		return fmt.Errorf("%w: %s must be YYYY-MM-DD", errArgs, name)
	}
	return nil
}

// ---------------------------------------------------------------- tools

func (t *tools) whoami(ctx context.Context, u oa.User, _ json.RawMessage) (string, any, error) {
	info, err := t.as.UpstreamUserInfo(ctx, u.Subject)
	if err != nil {
		return "", nil, err
	}
	out := map[string]any{"subject": u.Subject}
	for _, k := range []string{"email", "email_verified", "name", "hd", "employee_id", "department"} {
		if v, ok := info[k]; ok {
			out[k] = v
		}
	}
	return fmt.Sprintf("You are signed in as %s (%v).", firstNonEmpty(u.Name, u.Email, u.Subject), info["email"]), out, nil
}

func firstNonEmpty(v ...string) string {
	for _, x := range v {
		if x != "" {
			return x
		}
	}
	return ""
}

func (t *tools) listTodos(ctx context.Context, u oa.User, args json.RawMessage) (string, any, error) {
	var a struct {
		Status   string `json:"status"`
		PageSize int    `json:"page_size"`
		Cursor   string `json:"cursor"`
	}
	if err := decode(args, &a); err != nil {
		return "", nil, err
	}
	if a.PageSize <= 0 {
		a.PageSize = 20
	}
	if a.PageSize > 50 {
		a.PageSize = 50
	}
	switch a.Status {
	case "", "pending", "approved", "rejected", "all":
	default:
		return "", nil, fmt.Errorf("%w: status must be pending, approved, rejected or all", errArgs)
	}
	p, err := t.oa.ListTodos(ctx, u, a.Status, a.PageSize, a.Cursor)
	if err != nil {
		return "", nil, err
	}
	if len(p.Items) == 0 {
		return "No OA to-dos.", p, nil
	}
	var b strings.Builder
	fmt.Fprintf(&b, "%d OA to-do(s):", len(p.Items))
	for _, it := range p.Items {
		fmt.Fprintf(&b, "\n- %s %s (%s, from %s", it.FlowID, it.Title, it.Type, it.Applicant)
		if it.Amount != "" {
			fmt.Fprintf(&b, ", %s", it.Amount)
		}
		b.WriteString(")")
	}
	if p.NextCursor != "" {
		b.WriteString("\nMore: call again with cursor " + p.NextCursor + ".")
	}
	return b.String(), p, nil
}

func (t *tools) getFlow(ctx context.Context, u oa.User, args json.RawMessage) (string, any, error) {
	var a struct {
		FlowID string `json:"flow_id"`
	}
	if err := decode(args, &a); err != nil {
		return "", nil, err
	}
	if err := need("flow_id", a.FlowID, 64); err != nil {
		return "", nil, err
	}
	f, err := t.oa.GetFlow(ctx, u, a.FlowID)
	if err != nil {
		return "", nil, err
	}
	return fmt.Sprintf("%s %s: %s, applicant %s, %d step(s) in the trail.", f.FlowID, f.Title, f.Status,
		f.Applicant, len(f.Trail)), f, nil
}

func (t *tools) searchFlows(ctx context.Context, u oa.User, args json.RawMessage) (string, any, error) {
	var a struct{ Keyword, From, To string }
	if err := decode(args, &a); err != nil {
		return "", nil, err
	}
	if err := errors.Join(optDate("from", a.From), optDate("to", a.To)); err != nil {
		return "", nil, err
	}
	items, err := t.oa.SearchFlows(ctx, u, a.Keyword, a.From, a.To)
	if err != nil {
		return "", nil, err
	}
	var b strings.Builder
	fmt.Fprintf(&b, "%d process(es) found.", len(items))
	for _, f := range items {
		fmt.Fprintf(&b, "\n- %s %s (%s)", f.FlowID, f.Title, f.Status)
	}
	return b.String(), map[string]any{"items": items}, nil
}

func (t *tools) searchContacts(ctx context.Context, u oa.User, args json.RawMessage) (string, any, error) {
	var a struct{ Query string }
	if err := decode(args, &a); err != nil {
		return "", nil, err
	}
	if err := need("query", a.Query, 100); err != nil {
		return "", nil, err
	}
	items, err := t.oa.SearchContacts(ctx, u, a.Query)
	if err != nil {
		return "", nil, err
	}
	var b strings.Builder
	fmt.Fprintf(&b, "%d colleague(s) found.", len(items))
	for _, c := range items {
		fmt.Fprintf(&b, "\n- %s %s, %s (%s)", c.EmployeeID, c.Name, c.Department, c.Email)
	}
	return b.String(), map[string]any{"items": items}, nil
}

func (t *tools) approve(ctx context.Context, u oa.User, args json.RawMessage) (string, any, error) {
	var a struct {
		FlowID         string `json:"flow_id"`
		Action         string `json:"action"`
		Comment        string `json:"comment"`
		TransferTo     string `json:"transfer_to"`
		IdempotencyKey string `json:"idempotency_key"`
	}
	if err := decode(args, &a); err != nil {
		return "", nil, err
	}
	if err := errors.Join(need("flow_id", a.FlowID, 64), need("action", a.Action, 20)); err != nil {
		return "", nil, err
	}
	if len(a.Comment) > 500 {
		return "", nil, fmt.Errorf("%w: comment is longer than 500", errArgs)
	}
	switch a.Action {
	case "approve", "reject":
	case "transfer":
		if err := need("transfer_to", a.TransferTo, 64); err != nil {
			return "", nil, err
		}
	default:
		return "", nil, fmt.Errorf("%w: action must be approve, reject or transfer", errArgs)
	}
	d, err := t.oa.Approve(ctx, u, a.FlowID, a.Action, a.Comment, a.TransferTo)
	if err != nil {
		return "", nil, err
	}
	return fmt.Sprintf("Done: %s %s, status now %s.", a.Action, d.FlowID, d.Status), d, nil
}

func (t *tools) createLeave(ctx context.Context, u oa.User, args json.RawMessage) (string, any, error) {
	var a struct {
		oa.Leave
		IdempotencyKey string `json:"idempotency_key"`
	}
	if err := decode(args, &a); err != nil {
		return "", nil, err
	}
	switch a.Type {
	case "annual", "sick", "personal", "other":
	default:
		return "", nil, fmt.Errorf("%w: type must be annual, sick, personal or other", errArgs)
	}
	if !dateRe.MatchString(a.Start) || !dateRe.MatchString(a.End) {
		return "", nil, fmt.Errorf("%w: start and end must be YYYY-MM-DD", errArgs)
	}
	if len(a.Reason) > 500 {
		return "", nil, fmt.Errorf("%w: reason is longer than 500", errArgs)
	}
	f, err := t.oa.CreateLeave(ctx, u, a.Leave)
	if err != nil {
		return "", nil, err
	}
	return fmt.Sprintf("Leave request %s filed (%s, %s to %s), waiting for approval.", f.FlowID, a.Type, a.Start, a.End), f, nil
}

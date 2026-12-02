package product

import (
	"encoding/json"
	"errors"
	"net/http"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/browser"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oauth"
)

// MaxSteps is the most steps one operation may have.
const MaxSteps = 40

// CheckSteps validates steps that come from outside the configuration.
func (p *Product) CheckSteps(steps []config.Step) error {
	if len(steps) == 0 || len(steps) > MaxSteps {
		return errors.New("steps: between 1 and 40 steps are required")
	}
	for i, s := range steps {
		if err := s.Check(p.Cfg.Browser.AllowEval); err != nil {
			return &browser.StepError{Index: i, Step: config.Step{Action: s.Action}, Msg: err.Error()}
		}
	}
	return nil
}

// API is the REST face of a product, for callers that do not speak MCP. The
// same Bearer tokens apply.
//
//	GET    /api/session    the state of the caller's OA session
//	DELETE /api/session    forget the session and revoke the caller's tokens
//	POST   /api/browser    {"steps":[…]}: run steps in a headless Chrome (scope oa.write).
//	                       409 session_expired with authorize_url when the OA session is gone
func (p *Product) API() http.Handler {
	mux := http.NewServeMux()
	reply := func(w http.ResponseWriter, status int, v any) {
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		w.WriteHeader(status)
		_ = json.NewEncoder(w).Encode(v)
	}
	fail := func(w http.ResponseWriter, status int, code, msg string) {
		reply(w, status, map[string]string{"error": code, "error_description": msg})
	}
	mux.HandleFunc("GET /api/session", func(w http.ResponseWriter, r *http.Request) {
		reply(w, http.StatusOK, p.Status(r.Context(), oauth.Caller(r.Context()).Subject))
	})
	mux.HandleFunc("DELETE /api/session", func(w http.ResponseWriter, r *http.Request) {
		p.Forget(r.Context(), oauth.Caller(r.Context()).Subject)
		w.WriteHeader(http.StatusNoContent)
	})
	mux.HandleFunc("POST /api/browser", func(w http.ResponseWriter, r *http.Request) {
		who := oauth.Caller(r.Context())
		if !who.HasScope("oa.write") || !*p.Cfg.Browser.GenericTools {
			fail(w, http.StatusForbidden, "insufficient_scope", "free browser steps need the oa.write scope and browser.genericTools")
			return
		}
		var body struct {
			Steps []config.Step `json:"steps"`
		}
		dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20))
		dec.DisallowUnknownFields()
		if err := dec.Decode(&body); err != nil {
			fail(w, http.StatusBadRequest, "invalid_request", "body must be {\"steps\":[…]}: "+err.Error())
			return
		}
		if err := p.CheckSteps(body.Steps); err != nil {
			fail(w, http.StatusBadRequest, "invalid_request", err.Error())
			return
		}
		res, err := p.Do(r.Context(), who.Subject, body.Steps)
		var se *browser.StepError
		switch {
		case err == nil:
			reply(w, http.StatusOK, res)
		case errors.Is(err, ErrReauth):
			link, _ := p.ReauthLink(r.Context(), who.Subject, who.ClientID)
			reply(w, http.StatusConflict, map[string]string{"error": "session_expired",
				"error_description": err.Error(), "authorize_url": link})
		case errors.Is(err, ErrBusy):
			fail(w, http.StatusConflict, "busy", err.Error())
		case errors.As(err, &se):
			reply(w, http.StatusUnprocessableEntity, map[string]any{"error": "step_failed",
				"error_description": se.Error(), "result": res})
		default:
			p.log.Error("api: browser operation failed", "sub", who.Subject, "err", err.Error())
			fail(w, http.StatusBadGateway, "browser_error", "the browser operation could not be run")
		}
	})
	return p.OAuth.Bearer(p.OAuth.RESTGuard(mux))
}

// Package oa is the OA system behind the tools. Backend is the contract;
// Demo serves sample data per user (to try the connector before the OA is
// connected), Gateway calls the intranet OA gateway over HTTPS with mTLS.
//
// The paths of a real OA are not known yet (design document section 4,
// "OA capability checklist"): Gateway takes them from configuration.
package oa

import (
	"context"
	"errors"
	"fmt"
)

// Errors of the backend; the tools turn them into tool errors.
var (
	ErrNotFound = errors.New("not found")
	// ErrReauth: the OA no longer accepts the user's credential.
	ErrReauth = errors.New("the OA authorization has expired")
	// ErrInvalid: the request was refused as invalid (wrong state, bad value).
	ErrInvalid = errors.New("invalid request")
)

// User is the caller, as the OA should see them.
type User struct {
	Subject string
	Email   string
	Name    string
	// UpstreamToken returns the user's upstream access token (mode 1B: the
	// OA accepts tokens of its own OAuth server). Nil when not available.
	UpstreamToken func(ctx context.Context) (string, error)
}

// Todo is an item waiting for the user.
type Todo struct {
	FlowID    string `json:"flow_id"`
	Title     string `json:"title"`
	Type      string `json:"type"`
	Applicant string `json:"applicant"`
	Amount    string `json:"amount,omitempty"`
	Status    string `json:"status"`
	Created   string `json:"created"`
	Urgent    bool   `json:"urgent"`
}

// Step is one entry of an approval trail.
type Step struct {
	Node    string `json:"node"`
	Actor   string `json:"actor"`
	Action  string `json:"action"`
	Comment string `json:"comment,omitempty"`
	At      string `json:"at"`
}

// Flow is a process instance with its form and trail.
type Flow struct {
	FlowID    string            `json:"flow_id"`
	Title     string            `json:"title"`
	Type      string            `json:"type"`
	Applicant string            `json:"applicant"`
	Status    string            `json:"status"`
	Created   string            `json:"created"`
	Form      map[string]string `json:"form"`
	Trail     []Step            `json:"trail"`
}

// Contact is a directory entry.
type Contact struct {
	EmployeeID string `json:"employee_id"`
	Name       string `json:"name"`
	Department string `json:"department"`
	Email      string `json:"email"`
	Title      string `json:"title,omitempty"`
}

// TodoPage is one page of todos.
type TodoPage struct {
	Items      []Todo `json:"items"`
	NextCursor string `json:"next_cursor,omitempty"`
}

// Decision is the outcome of an approval action.
type Decision struct {
	FlowID string `json:"flow_id"`
	Action string `json:"action"`
	Status string `json:"status"`
}

// Leave is a leave request to file.
type Leave struct {
	Type   string `json:"type"`
	Start  string `json:"start"`
	End    string `json:"end"`
	Reason string `json:"reason"`
}

// Backend is what the tools call. Every method acts as u.
type Backend interface {
	ListTodos(ctx context.Context, u User, status string, pageSize int, cursor string) (*TodoPage, error)
	GetFlow(ctx context.Context, u User, flowID string) (*Flow, error)
	SearchFlows(ctx context.Context, u User, keyword, from, to string) ([]Flow, error)
	SearchContacts(ctx context.Context, u User, query string) ([]Contact, error)
	Approve(ctx context.Context, u User, flowID, action, comment, transferTo string) (*Decision, error)
	CreateLeave(ctx context.Context, u User, l Leave) (*Flow, error)
}

// Error is an OA failure other than the sentinel cases.
type Error struct {
	Status int
	Msg    string
}

func (e *Error) Error() string { return fmt.Sprintf("OA returned HTTP %d: %s", e.Status, e.Msg) }

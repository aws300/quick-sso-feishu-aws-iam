package oa

import (
	"context"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Demo keeps a small OA per user in memory, seeded on first use. Approvals
// and leave requests change it, so a Chat or Flow in Quick sees its own
// actions. It is for trying the connector; it is not an OA.
type Demo struct {
	mu    sync.Mutex
	users map[string]*demoUser
	now   func() time.Time
}

type demoUser struct {
	flows []*Flow
	seq   int
}

var _ Backend = (*Demo)(nil)

// NewDemo returns an empty demo OA.
func NewDemo() *Demo { return &Demo{users: map[string]*demoUser{}, now: time.Now} }

var demoContacts = []Contact{
	{"E10001", "Zhang Wei", "Finance", "zhang.wei@example.com", "Finance Manager"},
	{"E10002", "Li Na", "Human Resources", "li.na@example.com", "HR Business Partner"},
	{"E10003", "Wang Fang", "Engineering", "wang.fang@example.com", "Engineering Manager"},
	{"E10004", "Chen Jie", "Sales", "chen.jie@example.com", "Account Executive"},
	{"E10005", "Liu Yang", "Engineering", "liu.yang@example.com", "Software Engineer"},
}

func (d *Demo) user(u User) *demoUser {
	du, ok := d.users[u.Subject]
	if ok {
		return du
	}
	day := d.now().Truncate(24 * time.Hour)
	ts := func(h int) string { return day.Add(time.Duration(h) * time.Hour).UTC().Format(time.RFC3339) }
	du = &demoUser{seq: 5, flows: []*Flow{
		{FlowID: "WF-1001", Title: "Travel expenses, customer visit Shanghai", Type: "expense", Applicant: "Liu Yang",
			Status: "pending", Created: ts(-20), Form: map[string]string{"amount": "3860.00 CNY", "project": "Northwind rollout"},
			Trail: []Step{{"submit", "Liu Yang", "submitted", "", ts(-20)}}},
		{FlowID: "WF-1002", Title: "Purchase: 20 laptops for new hires", Type: "purchase", Applicant: "Wang Fang",
			Status: "pending", Created: ts(-5), Form: map[string]string{"amount": "186000.00 CNY", "vendor": "Contoso IT"},
			Trail: []Step{{"submit", "Wang Fang", "submitted", "", ts(-5)}, {"department", "Zhang Wei", "approved", "Budget available", ts(-3)}}},
		{FlowID: "WF-1003", Title: "Annual leave 3 days", Type: "leave", Applicant: "Chen Jie", Status: "pending",
			Created: ts(-2), Form: map[string]string{"start": day.AddDate(0, 0, 7).Format("2006-01-02"),
				"end": day.AddDate(0, 0, 9).Format("2006-01-02"), "type": "annual"},
			Trail: []Step{{"submit", "Chen Jie", "submitted", "Family trip", ts(-2)}}},
		{FlowID: "WF-1004", Title: "Contract review: Fabrikam reseller agreement", Type: "contract", Applicant: "Chen Jie",
			Status: "approved", Created: ts(-72), Form: map[string]string{"amount": "1200000.00 CNY"},
			Trail: []Step{{"submit", "Chen Jie", "submitted", "", ts(-72)}, {"legal", "Li Na", "approved", "", ts(-50)}}},
		{FlowID: "WF-1005", Title: "Training budget Q1", Type: "expense", Applicant: "Li Na", Status: "pending",
			Created: ts(-1), Form: map[string]string{"amount": "8000.00 CNY"},
			Trail: []Step{{"submit", "Li Na", "submitted", "", ts(-1)}}},
	}}
	d.users[u.Subject] = du
	return du
}

func copyFlow(f *Flow) Flow {
	c := *f
	c.Form = map[string]string{}
	for k, v := range f.Form {
		c.Form[k] = v
	}
	c.Trail = slices.Clone(f.Trail)
	return c
}

func todoOf(f *Flow) Todo {
	urgent := f.Form["amount"] != "" && len(strings.Split(f.Form["amount"], ".")[0]) >= 6
	return Todo{FlowID: f.FlowID, Title: f.Title, Type: f.Type, Applicant: f.Applicant, Amount: f.Form["amount"],
		Status: f.Status, Created: f.Created, Urgent: urgent}
}

// ListTodos implements Backend: flows still pending, newest first.
func (d *Demo) ListTodos(_ context.Context, u User, status string, pageSize int, cursor string) (*TodoPage, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if status == "" {
		status = "pending"
	}
	var all []Todo
	for _, f := range d.user(u).flows {
		if f.Applicant != u.Name && (status == "all" || f.Status == status) {
			all = append(all, todoOf(f))
		}
	}
	slices.SortFunc(all, func(a, b Todo) int { return strings.Compare(b.Created, a.Created) })
	start, _ := strconv.Atoi(cursor)
	if start < 0 || start > len(all) {
		return nil, fmt.Errorf("%w: bad cursor", ErrInvalid)
	}
	end := min(start+pageSize, len(all))
	p := &TodoPage{Items: all[start:end]}
	if end < len(all) {
		p.NextCursor = strconv.Itoa(end)
	}
	return p, nil
}

func (d *Demo) find(u User, id string) (*Flow, error) {
	for _, f := range d.user(u).flows {
		if f.FlowID == id {
			return f, nil
		}
	}
	return nil, ErrNotFound
}

// GetFlow implements Backend.
func (d *Demo) GetFlow(_ context.Context, u User, id string) (*Flow, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	f, err := d.find(u, id)
	if err != nil {
		return nil, err
	}
	c := copyFlow(f)
	return &c, nil
}

// SearchFlows implements Backend: keyword in title/applicant/type, created
// between from and to (YYYY-MM-DD, inclusive, both optional).
func (d *Demo) SearchFlows(_ context.Context, u User, keyword, from, to string) ([]Flow, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	kw := strings.ToLower(keyword)
	var out []Flow
	for _, f := range d.user(u).flows {
		day := f.Created[:10]
		if kw != "" && !strings.Contains(strings.ToLower(f.Title+" "+f.Applicant+" "+f.Type), kw) {
			continue
		}
		if (from != "" && day < from) || (to != "" && day > to) {
			continue
		}
		out = append(out, copyFlow(f))
	}
	return out, nil
}

// SearchContacts implements Backend.
func (d *Demo) SearchContacts(_ context.Context, _ User, query string) ([]Contact, error) {
	q := strings.ToLower(query)
	var out []Contact
	for _, c := range demoContacts {
		if strings.Contains(strings.ToLower(c.Name+" "+c.Department+" "+c.Email+" "+c.EmployeeID), q) {
			out = append(out, c)
		}
	}
	return out, nil
}

// Approve implements Backend.
func (d *Demo) Approve(_ context.Context, u User, id, action, comment, transferTo string) (*Decision, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	f, err := d.find(u, id)
	if err != nil {
		return nil, err
	}
	if f.Status != "pending" {
		return nil, fmt.Errorf("%w: %s is %s, not pending", ErrInvalid, id, f.Status)
	}
	actor := u.Name
	if actor == "" {
		actor = u.Email
	}
	step := Step{Node: "approval", Actor: actor, Comment: comment, At: d.now().UTC().Format(time.RFC3339)}
	switch action {
	case "approve":
		f.Status, step.Action = "approved", "approved"
	case "reject":
		f.Status, step.Action = "rejected", "rejected"
	case "transfer":
		if transferTo == "" {
			return nil, fmt.Errorf("%w: transfer_to is required for transfer", ErrInvalid)
		}
		step.Action = "transferred to " + transferTo
	default:
		return nil, fmt.Errorf("%w: unknown action %q", ErrInvalid, action)
	}
	f.Trail = append(f.Trail, step)
	return &Decision{FlowID: id, Action: action, Status: f.Status}, nil
}

// CreateLeave implements Backend.
func (d *Demo) CreateLeave(_ context.Context, u User, l Leave) (*Flow, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if l.End < l.Start {
		return nil, fmt.Errorf("%w: end is before start", ErrInvalid)
	}
	du := d.user(u)
	du.seq++
	applicant := firstOf(u.Name, u.Email, u.Subject)
	now := d.now().UTC().Format(time.RFC3339)
	f := &Flow{FlowID: fmt.Sprintf("WF-%d", 1000+du.seq), Title: fmt.Sprintf("Leave (%s) %s to %s", l.Type, l.Start, l.End),
		Type: "leave", Applicant: applicant, Status: "pending", Created: now,
		Form:  map[string]string{"type": l.Type, "start": l.Start, "end": l.End, "reason": l.Reason},
		Trail: []Step{{"submit", applicant, "submitted", l.Reason, now}}}
	du.flows = append(du.flows, f)
	c := copyFlow(f)
	return &c, nil
}

func firstOf(v ...string) string {
	for _, x := range v {
		if x != "" {
			return x
		}
	}
	return ""
}

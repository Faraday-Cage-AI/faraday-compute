package budget

import "errors"

// Conflict is a refusal the operator reports as 409 with its message. An
// unavailable budget is one whose records cannot safely authorize spend.
type Conflict struct {
	Message     string
	Unavailable bool
}

func (e *Conflict) Error() string { return e.Message }

func conflict(message string) error { return &Conflict{Message: message} }

func unavailable(message string) error { return &Conflict{Message: message, Unavailable: true} }

// RequestError carries the status and code of an admission refusal. The
// inference path reports it to the caller of the model endpoint.
type RequestError struct {
	Status  int
	Message string
	Code    string
}

func (e *RequestError) Error() string { return e.Message }

// ErrNotFound reports a budget, request or endpoint that does not exist.
var ErrNotFound = errors.New("not found")

var incomplete = "Incomplete workspace budget accounting. Ask the operator to review."

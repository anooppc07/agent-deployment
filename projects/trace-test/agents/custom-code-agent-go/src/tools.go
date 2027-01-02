package main

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/microsoft/agent-framework-go/tool"
	"github.com/microsoft/agent-framework-go/tool/functool"
)

// EXAMPLE: replace with your own rule. Keep it the same as in instructions.md.
var workingDays = map[string]int{"standard": 3}

type dueDateInput struct {
	RequestType string `json:"request_type" jsonschema:"The kind of request. Allowed value: standard."`
	SubmittedOn string `json:"submitted_on" jsonschema:"The day the request was submitted, as YYYY-MM-DD."`
}

// requestDueDate is your own code. The model decides when to call it; Go does the arithmetic, so the date is never a guess.
func requestDueDate() tool.Tool {
	return functool.MustNew(functool.Config{
		Name:        "request_due_date",
		Description: "Return the date by which a request is completed. Counts Monday to Friday; public holidays are not counted.",
	}, func(_ context.Context, in dueDateInput) (string, error) { return dueDate(in), nil })
}

// dueDate treats its arguments as untrusted, because the model chooses them. A refusal is a sentence the model can pass on.
func dueDate(in dueDateInput) string {
	days, ok := workingDays[strings.ToLower(strings.TrimSpace(in.RequestType))]
	if !ok {
		return "Unknown request type. Known types: standard."
	}
	day, err := time.Parse(time.DateOnly, strings.TrimSpace(in.SubmittedOn))
	if err != nil {
		return "submitted_on must be a real date written as YYYY-MM-DD."
	}
	if day.Year() < 2000 || day.Year() > 2100 {
		return fmt.Sprintf("submitted_on must be between the years 2000 and 2100, not %d.", day.Year())
	}
	for days > 0 {
		day = day.AddDate(0, 0, 1)
		if day.Weekday() != time.Saturday && day.Weekday() != time.Sunday {
			days--
		}
	}
	return day.Format(time.DateOnly)
}

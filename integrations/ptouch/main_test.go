package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"errors"
	pt "github.com/crmin/ptouch-go"
	"image"
	"image/png"
	"io"
	"strings"
	"testing"
	"time"
)

func TestNoDataIsFailedAndPartialDataNeverRetries(t *testing.T) {
	device := &pt.PrinterStatusError{Status: pt.Status{Type: pt.StatusError, ErrorInfo2: 4}}
	for _, tc := range []struct {
		sent       int
		completion pt.Completion
		want       string
	}{
		{0, pt.Indeterminate, "failed"}, {1, pt.Failed, "outcome_unknown"},
		{100, pt.SentUnconfirmed, "sent_unconfirmed"}, {100, pt.Completed, "outcome_unknown"},
	} {
		state, detail := printOutcome(pt.JobResult{BytesSent: tc.sent, Completion: tc.completion}, device)
		if state != tc.want {
			t.Fatalf("%+v: %s", tc, state)
		}
		if !strings.Contains(detail, "00/04") {
			t.Fatal("Undocumented device code was hidden:", detail)
		}
	}
	state, _ := printOutcome(pt.JobResult{BytesSent: 100, Completion: pt.Completed}, nil)
	if state != "completed" {
		t.Fatal(state)
	}
}

func TestKnownAndUnrecognisedDeviceErrorsStayVisible(t *testing.T) {
	if statusProblem(pt.Status{}) != "" {
		t.Fatal("Healthy status marked as error")
	}
	if !strings.Contains(statusProblem(pt.Status{Errors: []pt.PrinterError{pt.ErrorCoverOpen}}), "cover open") {
		t.Fatal("Known error missing")
	}
	if statusProblem(pt.Status{ErrorInfo2: 4}) == "" {
		t.Fatal("Unknown error bit ignored")
	}
}

type fakeStatus struct{ calls int }

func (f *fakeStatus) Snapshot(context.Context) (pt.StatusObservation, error) {
	f.calls++
	return pt.StatusObservation{}, nil
}
func (f *fakeStatus) Next(ctx context.Context) (pt.StatusObservation, error) { return f.Snapshot(ctx) }
func (f *fakeStatus) Close() error                                           { return nil }

func TestSNMPPollingIsBoundedAndCancellable(t *testing.T) {
	f := &fakeStatus{}
	p := &pacedStatus{StatusProvider: f, interval: 30 * time.Millisecond}
	p.Snapshot(context.Background())
	start := time.Now()
	p.Next(context.Background())
	if time.Since(start) < p.interval {
		t.Fatal("Polling was not paced")
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := p.Next(ctx); !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	if f.calls != 2 {
		t.Fatal("Cancelled poll reached device")
	}
}

func TestChainedPageControlsAndOnlyOneFinalFeed(t *testing.T) {
	for _, tape := range []int{18, 24} {
		media, _ := pt.TZe(float64(tape))
		profile, _ := pt.LookupModel(pt.ModelPTP750W)
		pins, _ := profile.PinConfig(media)
		im := image.NewGray(image.Rect(0, 0, 60, pins.PrintPins))
		var buf bytes.Buffer
		png.Encode(&buf, im)
		s := base64.StdEncoding.EncodeToString(buf.Bytes())
		for _, finishing := range []string{"batch-half", "single-full", "single-half"} {
			for _, count := range []int{1, 3} {
				r := Request{Images: []string{s, s, s}[:count], Tape: tape, Finishing: finishing}
				pages, err := preparePages(context.Background(), r, profile, media)
				if err != nil {
					t.Fatal(err)
				}
				for i, page := range pages {
					var advanced, mode byte = 0x08, 0x40
					if finishing == "single-half" {
						mode, advanced = 0, 0x0c
					}
					if finishing == "batch-half" && count > 1 {
						advanced = 0x04
						if i == count-1 {
							advanced = 0x0c
						}
					}
					if !bytes.Contains(page, []byte{0x1b, 0x69, 0x4d, mode}) || !bytes.Contains(page, []byte{0x1b, 0x69, 0x4b, advanced}) {
						t.Fatalf("unexpected cutter, %s page %d of %d", finishing, i+1, count)
					}
					end := byte(0x0c)
					if i == count-1 {
						end = 0x1a
					}
					if page[len(page)-1] != end || (i == 0) != bytes.HasPrefix(page, pt.EncodeInitialization(profile)) {
						t.Fatalf("unexpected feed or initialization for page %d of %d", i+1, count)
					}
				}
			}
		}
	}
}

type statusSequence struct {
	fakeStatus
	states []pt.Status
}

func (s *statusSequence) Next(context.Context) (pt.StatusObservation, error) {
	if s.calls >= len(s.states) {
		return pt.StatusObservation{}, io.EOF
	}
	state := s.states[s.calls]
	s.calls++
	return pt.StatusObservation{Status: state}, nil
}
func frame(kind pt.StatusType, phase pt.PhaseType) pt.Status {
	return pt.Status{ModelCode: 0x68, Type: kind, Phase: phase}
}
func TestCompletionUsesDistinctExplicitPageAcknowledgements(t *testing.T) {
	ready, printing, done := frame(pt.StatusReply, pt.PhaseEditing), frame(pt.StatusPhaseChange, pt.PhasePrinting), frame(pt.StatusCompleted, pt.PhaseEditing)
	fault := frame(pt.StatusError, pt.PhaseEditing)
	fault.ErrorInfo2 = 4
	for _, tc := range []struct {
		name      string
		baseline  pt.Status
		sequence  []pt.Status
		want      int
		deviceErr bool
	}{
		{"only idle", ready, []pt.Status{ready, ready}, 0, false},
		{"busy then idle", ready, []pt.Status{printing, ready}, 0, false},
		{"stale explicit", done, []pt.Status{done, done}, 0, false},
		{"same completion persists", ready, []pt.Status{done, done, done}, 1, false},
		{"second and third complete", ready, []pt.Status{printing, done, printing, done, ready, done}, 3, false},
		{"unknown error", ready, []pt.Status{printing, done, fault}, 1, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := observe(context.Background(), &statusSequence{states: tc.sequence}, pt.StatusObservation{Status: tc.baseline}, 3)
			var device *pt.PrinterStatusError
			if r.confirmed != tc.want || errors.As(r.err, &device) != tc.deviceErr {
				t.Fatalf("%+v", r)
			}
		})
	}
}

type partialConnection struct {
	pt.Connection
	writes int
	closed bool
}

func (p *partialConnection) Write(context.Context, []byte) (int, error) {
	p.writes++
	return 1, io.ErrUnexpectedEOF
}
func (p *partialConnection) Close() error { p.closed = true; return nil }
func TestPartialWriteIsNeverReplayed(t *testing.T) {
	conn := &partialConnection{}
	r, _, err := send(context.Background(), conn, &statusSequence{}, pt.StatusObservation{}, [][]byte{{1, 2}, {3, 4}})
	state, _ := printOutcome(r, err)
	if conn.writes != 1 || !conn.closed || r.BytesSent != 1 || r.PagesSent != 0 || state != "outcome_unknown" {
		t.Fatal(r, state, err)
	}
}

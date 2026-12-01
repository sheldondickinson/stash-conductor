package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"errors"
	pt "github.com/crmin/ptouch-go"
	"image"
	"image/color"
	"image/png"
	"io"
	"net"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestOutcomeSeparatesTransmissionFromDeviceEvidence(t *testing.T) {
	fault := errors.New("Printer reports cover open.")
	for _, tc := range []struct {
		sent          int
		completion    pt.Completion
		e             evidence
		err           error
		state, reason string
	}{
		{0, pt.Indeterminate, evidence{}, context.DeadlineExceeded, "failed", "transfer_timeout"},
		{2, pt.Indeterminate, evidence{reserved: 3}, context.DeadlineExceeded, "outcome_unknown", "transfer_timeout"},
		{2, pt.Indeterminate, evidence{}, io.ErrUnexpectedEOF, "outcome_unknown", "transfer_error"},
		{4, pt.Indeterminate, evidence{fault: true, err: fault, reserved: 1}, fault, "outcome_unknown", "device_error"},
		{4, pt.SentUnconfirmed, evidence{}, io.EOF, "sent_unconfirmed", "confirmation_unavailable"},
		{4, pt.SentUnconfirmed, evidence{reserved: 4}, context.Canceled, "sent_unconfirmed", "reserved_status"},
		{4, pt.Completed, evidence{reserved: 1, confirmed: 2}, nil, "completed", "printer_confirmed"},
	} {
		state, _, reason := printOutcome(pt.JobResult{BytesEncoded: 4, BytesSent: tc.sent, Completion: tc.completion}, tc.e, tc.err)
		if state != tc.state || reason != tc.reason {
			t.Fatalf("%+v: got %s, %s", tc, state, reason)
		}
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
			for _, count := range []int{1, 2, 3} {
				r := Request{Images: []string{s, s, s}[:count], Tape: tape, Finishing: finishing}
				pages, err := preparePages(context.Background(), r, profile, media)
				if err != nil {
					t.Fatal(err)
				}
				if finishing == "batch-half" && count > 1 {
					// The original Stash Chain option used this pinned preset. This
					// compressible image also makes every raster byte comparable.
					label := pt.NewImageLabel(im, pt.ImageOptions{SourceDPI: 180, Sizing: pt.ImageSizingExact, Threshold: 128})
					legacy, err := pt.Prepare(context.Background(), pt.ModelPTP750W, []pt.Label{label, label, label}[:count], media, pt.PrintOptions{Finishing: pt.FinishBatchHalf, MarginMM: 2})
					if err != nil {
						t.Fatal(err)
					}
					if !bytes.Equal(bytes.Join(pages, nil), legacy.Payload()) {
						t.Fatalf("%d mm, %d pages: original Chain byte stream changed", tape, count)
					}
				}
				for i, page := range pages {
					var advanced, mode byte = 0x08, 0x40
					if finishing == "single-half" {
						mode, advanced = 0, 0x0c
					}
					if finishing == "batch-half" && count > 1 {
						mode, advanced = 0, 0x0c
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
	reserved := frame(pt.StatusError, pt.PhaseEditing)
	reserved.ErrorInfo2 = 4
	fault := reserved
	fault.ErrorInfo1 = 1
	for _, tc := range []struct {
		name                      string
		baseline                  pt.Status
		sequence                  []pt.Status
		sent, confirmed, reserved int
		fault                     bool
	}{
		{"only idle", ready, []pt.Status{ready, ready}, 3, 0, 0, false},
		{"busy then idle", ready, []pt.Status{printing, ready}, 3, 0, 0, false},
		{"stale explicit", done, []pt.Status{done, done}, 3, 0, 0, false},
		{"same completion persists", ready, []pt.Status{done, done, done}, 3, 1, 0, false},
		{"three distinct completions", ready, []pt.Status{printing, done, printing, done, ready, done}, 3, 3, 0, false},
		{"cannot acknowledge future pages", ready, []pt.Status{done, ready, done, ready, done}, 1, 1, 0, false},
		{"reserved persists", ready, []pt.Status{reserved, reserved, reserved}, 3, 0, 3, false},
		{"reserved then idle", ready, []pt.Status{reserved, ready}, 3, 0, 1, false},
		{"completion after reserved", ready, []pt.Status{reserved, done}, 3, 1, 1, false},
		{"reserved does not rearm completion", ready, []pt.Status{done, reserved, done}, 3, 1, 1, false},
		{"hard error after reserved", ready, []pt.Status{reserved, fault, done}, 3, 0, 1, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var sent atomic.Int32
			sent.Store(int32(tc.sent))
			e := observe(context.Background(), &statusSequence{states: tc.sequence}, pt.StatusObservation{Status: tc.baseline}, 3, &sent)
			if e.confirmed != tc.confirmed || e.reserved != tc.reserved || e.fault != tc.fault {
				t.Fatalf("unexpected result %+v", e)
			}
		})
	}
}

func TestPreflightRequiresFreshReadyAfterPriorBatch(t *testing.T) {
	media, _ := pt.TZe(24)
	ready := frame(pt.StatusReply, pt.PhaseEditing)
	ready.MediaKind, ready.MediaWidthMM = media.Kind, media.ProtocolWidthMM
	reserved := ready
	reserved.Type, reserved.ErrorInfo2 = pt.StatusError, 4
	busy := ready
	busy.Type, busy.Phase = pt.StatusPhaseChange, pt.PhasePrinting
	bad := reserved
	bad.ErrorInfo1 = 1
	for _, tc := range []struct {
		first   pt.Status
		next    []pt.Status
		success bool
		calls   int
	}{
		{ready, nil, true, 0},
		{reserved, []pt.Status{busy, ready}, true, 2},
		{busy, []pt.Status{reserved}, false, 1},
		{bad, []pt.Status{ready}, false, 0},
		{reserved, []pt.Status{bad, ready}, false, 1},
	} {
		seq := &statusSequence{states: tc.next}
		last, problem := waitReady(context.Background(), seq, pt.StatusObservation{Status: tc.first}, media)
		if (problem == "") != tc.success || seq.calls != tc.calls || (tc.success && last.Status.Type != pt.StatusReply) {
			t.Fatalf("first=%v calls=%d last=%+v problem=%q", tc.first, seq.calls, last, problem)
		}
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
	r, e, err := send(context.Background(), conn, &statusSequence{}, pt.StatusObservation{}, [][]byte{{1, 2}, {3, 4}})
	state, _, reason := printOutcome(r, e, err)
	if conn.writes != 1 || !conn.closed || r.BytesSent != 1 || r.PagesSent != 0 || state != "outcome_unknown" || reason != "transfer_error" {
		t.Fatal(r, state, err)
	}
}

func TestCompletePageAtErrorBoundaryIsCounted(t *testing.T) {
	conn := &partialConnection{}
	r, e, err := send(context.Background(), conn, &statusSequence{}, pt.StatusObservation{}, [][]byte{{1}, {2}})
	state, _, _ := printOutcome(r, e, err)
	if r.BytesSent != 1 || r.PagesSent != 1 || conn.writes != 1 || state != "outcome_unknown" {
		t.Fatal(r, state, err)
	}
}

// Model a second socket write that has accepted a prefix and cannot observe
// context cancellation from inside the kernel. Only Close unblocks it.
type blockedWriteConnection struct {
	pt.Connection
	blocked chan struct{}
	closed  chan struct{}
	closes  atomic.Int32
	writes  int
}

func (c *blockedWriteConnection) Write(_ context.Context, p []byte) (int, error) {
	c.writes++
	if c.writes == 1 {
		return len(p), nil
	}
	close(c.blocked)
	select {
	case <-c.closed:
		return 1, net.ErrClosed
	case <-time.After(2 * time.Second):
		return 0, errors.New("blocked write was not interrupted")
	}
}

func (c *blockedWriteConnection) Close() error {
	if c.closes.Add(1) == 1 {
		close(c.closed)
	}
	return nil
}

type coverOpenAfter struct {
	fakeStatus
	after <-chan struct{}
}

func (p *coverOpenAfter) Next(ctx context.Context) (pt.StatusObservation, error) {
	select {
	case <-p.after:
		s := frame(pt.StatusError, pt.PhasePrinting)
		s.ErrorInfo2 = 0x10
		s.Errors = []pt.PrinterError{pt.ErrorCoverOpen}
		return pt.StatusObservation{Status: s}, nil
	case <-ctx.Done():
		return pt.StatusObservation{}, ctx.Err()
	}
}

func TestHardFaultClosesStreamOnceDuringOrAfterSend(t *testing.T) {
	for _, partial := range []bool{true, false} {
		conn := &blockedWriteConnection{blocked: make(chan struct{}), closed: make(chan struct{})}
		pages := [][]byte{{1, 2}}
		trigger, wantBytes, wantWrites := conn.closed, 2, 1
		if partial {
			// Wait for page two to block before reporting the fault.
			trigger, wantBytes, wantWrites = conn.blocked, 3, 2
			pages = append(pages, []byte{3, 4}, []byte{5, 6})
		}
		status := &coverOpenAfter{after: trigger}
		r, e, err := send(context.Background(), conn, status, pt.StatusObservation{}, pages)
		state, detail, reason := printOutcome(r, e, err)
		if partial && !errors.Is(err, net.ErrClosed) {
			t.Fatalf("blocked write returned %v", err)
		}
		if conn.closes.Load() != 1 || conn.writes != wantWrites || r.BytesSent != wantBytes || r.PagesSent != 1 || r.PagesConfirmed != 0 || state != "outcome_unknown" || reason != "device_error" || !strings.Contains(detail, "cover open") {
			t.Fatalf("partial=%v closes=%d writes=%d result=%+v state=%s reason=%s detail=%s", partial, conn.closes.Load(), conn.writes, r, state, reason, detail)
		}
	}
}

type recordingConnection struct {
	pt.Connection
	wire   bytes.Buffer
	closed bool
}

func (c *recordingConnection) Write(_ context.Context, p []byte) (int, error) {
	return c.wire.Write(p)
}
func (c *recordingConnection) Close() error {
	c.closed = true
	return nil
}

type persistentReserved struct{ fakeStatus }

func (p *persistentReserved) Snapshot(ctx context.Context) (pt.StatusObservation, error) {
	if err := ctx.Err(); err != nil {
		return pt.StatusObservation{}, err
	}
	// Use the pinned decoder on a Brother frame with the sole reserved bit.
	raw := make([]byte, pt.StatusFrameSize)
	copy(raw, []byte{0x80, 0x20, 0x42, 0x30, 0x68})
	raw[9], raw[18] = 4, 2
	s, err := pt.DecodeStatus(raw, pt.ModelPTP750W)
	return pt.StatusObservation{Status: s}, err
}
func TestPersistentReservedReportHasBoundedConfirmationTail(t *testing.T) {
	t.Parallel()
	conn := &recordingConnection{}
	status := &pacedStatus{StatusProvider: &persistentReserved{}, interval: 500 * time.Millisecond}
	// No job deadline: the tail itself must release this simulated job.
	start := time.Now()
	r, e, err := send(context.Background(), conn, status, pt.StatusObservation{}, [][]byte{{1, 2}, {3, 4}})
	elapsed := time.Since(start)
	state, _, reason := printOutcome(r, e, err)
	if elapsed < confirmationTail || elapsed > confirmationTail+2*time.Second || e.reserved < 2 || e.polls != e.reserved || e.last.Status.ErrorInfo2 != 4 || r.PagesSent != 2 || r.PagesConfirmed != 0 || r.BytesSent != 4 || state != "sent_unconfirmed" || reason != "reserved_status" || !conn.closed || !bytes.Equal(conn.wire.Bytes(), []byte{1, 2, 3, 4}) {
		t.Fatalf("after %s got %+v %+v %s %s", elapsed, r, e, state, reason)
	}
}

// Exercise the pinned raw network transport. The simulated receiver leaves
// its socket unread longer than the former five-second write deadline, then
// drains and hashes a single stream. The payload is arbitrary synthetic data.
func TestSlowTCPReceiverGetsWholeBatchOnce(t *testing.T) {
	t.Parallel()
	listener, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	page := bytes.Repeat([]byte("synthetic fixture"), 32*1024)
	var pages [][]byte
	expected := sha256.New()
	for i := 0; i < 36; i++ {
		pages = append(pages, page)
		expected.Write(page)
	}
	received := make(chan []byte, 1)
	go func() {
		c, err := listener.AcceptTCP()
		if err != nil {
			received <- nil
			return
		}
		defer c.Close()
		c.SetReadDeadline(time.Now().Add(24 * time.Second))
		<-time.After(6 * time.Second)
		digest := sha256.New()
		_, err = io.Copy(digest, c)
		if err != nil {
			received <- nil
			return
		}
		received <- digest.Sum(nil)
	}()
	conn, err := openPrintConnection(ctx, "127.0.0.1", uint16(listener.Addr().(*net.TCPAddr).Port))
	if err != nil {
		t.Fatal(err)
	}
	r, e, err := send(ctx, conn, &statusSequence{}, pt.StatusObservation{}, pages)
	state, _, _ := printOutcome(r, e, err)
	if got := <-received; !bytes.Equal(got, expected.Sum(nil)) || r.PagesSent != 36 || r.BytesSent != r.BytesEncoded || state != "sent_unconfirmed" {
		t.Fatalf("digest=%x result=%+v state=%s error=%v", got, r, state, err)
	}
}

// Decode independently of the encoder, consuming a single G or Z command.
// Section 4 (pp. 35–37) defines both the TIFF packets and a 128-pin row.
func readP750WRow(t *testing.T, stream *bytes.Reader) []byte {
	t.Helper()
	cmd, err := stream.ReadByte()
	if err != nil {
		t.Fatal(err)
	}
	if cmd == 'Z' {
		return make([]byte, 16)
	}
	if cmd != 'G' {
		t.Fatalf("expected raster marker, got %02x", cmd)
	}
	var length uint16
	if err := binary.Read(stream, binary.LittleEndian, &length); err != nil {
		t.Fatal(err)
	}
	if length < 2 || length > 17 {
		t.Fatalf("bad record length %d", length)
	}
	packet := make([]byte, length)
	if _, err := io.ReadFull(stream, packet); err != nil {
		t.Fatal(err)
	}
	if length == 17 && packet[0] != 15 {
		t.Fatalf("17-byte record must be one literal packet: %x", packet)
	}
	var row []byte
	for len(packet) > 0 {
		op := int(int8(packet[0]))
		packet = packet[1:]
		if op >= 0 {
			if len(packet) < op+1 {
				t.Fatal("incomplete literal")
			}
			row = append(row, packet[:op+1]...)
			packet = packet[op+1:]
		} else {
			if op == -128 || len(packet) == 0 {
				t.Fatal("invalid run")
			}
			row = append(row, bytes.Repeat(packet[:1], 1-op)...)
			packet = packet[1:]
		}
	}
	if len(row) != 16 {
		t.Fatalf("decoded %d bytes instead of 16", len(row))
	}
	return row
}

func TestP750WPackBitsDriverExamplesAndExpansion(t *testing.T) {
	// PT-P750W commercial-driver capture, raster reference section 2.2.3.
	driverRow := []byte{'G', 8, 0, 0xf6, 0, 4, 0x16, 0x99, 0x6c, 0x98, 0x6c}
	raw := append(make([]byte, 11), 0x16, 0x99, 0x6c, 0x98, 0x6c)
	if !bytes.Equal(readP750WRow(t, bytes.NewReader(driverRow)), raw) || !bytes.Equal(encodeP750WLine(raw), driverRow) {
		t.Fatal("driver raster fixture differs")
	}

	// A run of three in the middle of two literal groups previously produced
	// a 17-byte mixed packet, which the P750W spec requires treating as literal.
	mixed := []byte{1, 2, 3, 4, 5, 0xff, 0xff, 0xff, 6, 7, 8, 9, 10, 11, 12, 13}
	want := append([]byte{'G', 17, 0, 15}, mixed...)
	if got := encodeP750WLine(mixed); !bytes.Equal(got, want) {
		t.Fatalf("expanded packet %x, want %x", got, want)
	}
}

func TestPreparedStripUsesHalfCutOnEveryPageAndDecodesOriginalPixels(t *testing.T) {
	profile, _ := pt.LookupModel(pt.ModelPTP750W)
	for _, tape := range []int{18, 24} {
		media, _ := pt.TZe(float64(tape))
		height, left := 128, 0
		if tape == 18 {
			height, left = 112, 8
		}
		const width = 269 // exercises the high byte in the little-endian line count
		im := image.NewGray(image.Rect(0, 0, width, height))
		for y := 0; y < height; y++ {
			for x := 0; x < width; x++ {
				if x%7 == 0 || (x*y+y+x)%13 > 4 {
					im.SetGray(x, y, color.Gray{Y: 255})
				}
			}
		}
		var src bytes.Buffer
		if err := png.Encode(&src, im); err != nil {
			t.Fatal(err)
		}
		s := base64.StdEncoding.EncodeToString(src.Bytes())
		pages, err := preparePages(context.Background(), Request{Images: []string{s, s, s}, Finishing: "batch-half"}, profile, media)
		if err != nil {
			t.Fatal(err)
		}
		for i, page := range pages {
			stream := bytes.NewReader(page)
			// Width-only media validation, page marker, minimum margin and
			// compression bytes match Brother's published 128-pin sample.
			header := []byte{}
			if i == 0 {
				header = append(make([]byte, 100), 0x1b, 0x40)
			}
			marker := byte(1)
			if i == 0 {
				marker = 0
			}
			header = append(header, 0x1b, 0x69, 0x61, 1, 0x1b, 0x69, 0x7a, 0x84, 0, byte(tape), 0, 0x0d, 1, 0, 0, marker, 0)
			// Historical Chain mode requests half cut on every page. The sole
			// final feed command below closes the strip even on its last page.
			header = append(header, 0x1b, 0x69, 0x4d, 0, 0x1b, 0x69, 0x4b, 0x0c)
			header = append(header, 0x1b, 0x69, 0x64, 14, 0, 0x4d, 2)
			got := make([]byte, len(header))
			if _, err := io.ReadFull(stream, got); err != nil || !bytes.Equal(header, got) {
				t.Fatalf("page %d header: %x", i, got)
			}
			for x := 0; x < width; x++ {
				row := readP750WRow(t, stream)
				for pin := 0; pin < 128; pin++ {
					y := pin - left
					want := y >= 0 && y < height && im.GrayAt(x, y).Y == 0
					printed := row[pin/8]&(0x80>>uint(pin%8)) != 0
					if want != printed {
						t.Fatalf("page %d, column %d, pin %d changed", i, x, pin)
					}
				}
			}
			end := byte(0x0c)
			if i == len(pages)-1 {
				end = 0x1a
			}
			mark, err := stream.ReadByte()
			if err != nil || mark != end || stream.Len() != 0 {
				t.Fatal("invalid page terminator or extra print data")
			}
		}
	}
}

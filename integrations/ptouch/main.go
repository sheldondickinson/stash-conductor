// A fixed-model bridge. Only the trusted operator config can select a destination.
package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	pt "github.com/crmin/ptouch-go"
	"image/png"
	"io"
	"net"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type Config struct {
	Address   string `json:"address"`
	Community string `json:"community"`
}
type Request struct {
	Action    string   `json:"action"`
	Images    []string `json:"images"`
	Tape      int      `json:"tape_mm"`
	Finishing string   `json:"finishing"`
}

func output(v any)  { json.NewEncoder(os.Stdout).Encode(v) }
func fail(s string) { output(map[string]any{"state": "failed", "detail": s}); os.Exit(0) }

// The upstream SNMP Next method polls without a delay. Keep device polling
// bounded, including the preflight snapshots, and honour cancellation.
type pacedStatus struct {
	pt.StatusProvider
	interval time.Duration
	last     time.Time
}

func (p *pacedStatus) Snapshot(ctx context.Context) (pt.StatusObservation, error) {
	if wait := time.Until(p.last.Add(p.interval)); wait > 0 {
		timer := time.NewTimer(wait)
		defer timer.Stop()
		select {
		case <-ctx.Done():
			return pt.StatusObservation{}, ctx.Err()
		case <-timer.C:
		}
	}
	obs, err := p.StatusProvider.Snapshot(ctx)
	p.last = time.Now()
	return obs, err
}

func (p *pacedStatus) Next(ctx context.Context) (pt.StatusObservation, error) {
	return p.Snapshot(ctx)
}

func statusProblem(s pt.Status) string {
	if len(s.Errors) > 0 {
		return "Printer reports " + strings.ReplaceAll(fmt.Sprint(s.Errors), "-", " ") + "."
	}
	if s.Type == pt.StatusError || s.ErrorInfo1 != 0 || s.ErrorInfo2 != 0 {
		return fmt.Sprintf("Printer reported an unrecognised error (status %02X, code %02X/%02X). Check its lights and cassette.", byte(s.Type), s.ErrorInfo1, s.ErrorInfo2)
	}
	return ""
}

func statusDetail(s pt.Status) string {
	if reservedReport(s) {
		return "Printer reports status 02, code 00/04. Completion is unconfirmed."
	}
	if problem := statusProblem(s); problem != "" {
		return problem
	}
	return fmt.Sprintf("Reported tape: %d mm. No device error reported.", s.MediaWidthMM)
}

func printOutcome(result pt.JobResult, e evidence, err error) (state, detail, reason string) {
	reason = "transfer_error"
	var netErr net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &netErr) && netErr.Timeout()) {
		reason = "transfer_timeout"
	}
	if result.BytesSent == 0 {
		return "failed", "No print data sent.", reason
	}
	if result.Completion == pt.Completed && err == nil {
		return "completed", "Printer reported completion for every page.", "printer_confirmed"
	}
	if e.fault {
		return "outcome_unknown", "Printing needs inspection. " + e.err.Error(), "device_error"
	}
	if result.Completion == pt.SentUnconfirmed {
		if e.reserved > 0 {
			return "sent_unconfirmed", "All label data sent. Printer reports 02, code 00/04. Check the strip to confirm completion.", "reserved_status"
		}
		return "sent_unconfirmed", "All label data sent. Check the strip to confirm completion.", "confirmation_unavailable"
	}
	detail = fmt.Sprintf("Transmission stopped after %d of %d page payloads. Inspect the output before reprinting.", result.PagesSent, result.PagesPlanned)
	return "outcome_unknown", detail, reason
}

// The P750W has sixteen bytes per raster line. Brother's raster reference
// section 4 requires an entire literal line if PackBits would exceed 16
// bytes, even when the mixed encoding fits in a legal 17-byte G record.
func encodeP750WLine(line []byte) []byte {
	cmd := pt.EncodeRasterLine(line, pt.CompressionPackBits)
	if len(cmd) > 3+len(line) {
		return append([]byte{'G', 17, 0, 15}, line...)
	}
	return cmd
}

// Preserve the original FinishBatchHalf cutter controls for a multi-page
// strip. Intermediate FFs link pages; a single final 1A feeds and finishes.
func preparePages(ctx context.Context, r Request, profile pt.ModelProfile, media pt.Media) ([][]byte, error) {
	if r.Finishing != "batch-half" && r.Finishing != "single-full" && r.Finishing != "single-half" {
		return nil, errors.New("unsupported cut option")
	}
	pins, err := profile.PinConfig(media)
	if err != nil {
		return nil, err
	}
	pages := make([][]byte, 0, len(r.Images))
	for i, encoded := range r.Images {
		raw, err := base64.StdEncoding.DecodeString(encoded)
		if err != nil {
			return nil, errors.New("invalid image")
		}
		cfg, err := png.DecodeConfig(bytes.NewReader(raw))
		if err != nil || cfg.Width > 1500 || cfg.Height != pins.PrintPins {
			return nil, errors.New("invalid label dimensions")
		}
		im, err := png.Decode(bytes.NewReader(raw))
		if err != nil {
			return nil, err
		}
		label := pt.NewImageLabel(im, pt.ImageOptions{SourceDPI: 180, Sizing: pt.ImageSizingExact, Threshold: 128})
		bitmap, err := pt.RenderMonochrome(ctx, label, pt.RenderSpec{PrintPins: pins.PrintPins, HeadDPI: 180, FeedDPI: 180})
		if err != nil {
			return nil, err
		}
		lines, err := pt.Rasterize(bitmap, pins)
		if err != nil {
			return nil, err
		}
		last := i == len(r.Images)-1
		position := pt.PageMiddle
		if i == 0 {
			position = pt.PageFirst
		} else if last {
			position = pt.PageLast
		}
		opts := pt.PageOptions{MarginMM: 2, Compression: pt.CompressionPackBits}
		switch r.Finishing {
		case "batch-half":
			if len(r.Images) > 1 {
				opts.HalfCut = true
			} else {
				opts.AutoCut, opts.PageCountCut = true, 1
			}
		case "single-full":
			opts.AutoCut, opts.PageCountCut = true, 1
		case "single-half":
			opts.HalfCut = true
		}
		header, err := pt.EncodePageControl(profile, media, uint32(len(lines)), position, opts)
		if err != nil {
			return nil, err
		}
		var page bytes.Buffer
		if i == 0 {
			page.Write(pt.EncodeInitialization(profile))
		}
		page.Write(header)
		for _, line := range lines {
			page.Write(encodeP750WLine(line))
		}
		if last {
			page.WriteByte(0x1a)
		} else {
			page.WriteByte(0x0c)
		}
		pages = append(pages, page.Bytes())
	}
	return pages, nil
}

const (
	connectTimeout   = 5 * time.Second
	writeTimeout     = 60 * time.Second
	writeChunk       = 4 * 1024
	confirmationTail = 8 * time.Second
	readyWait        = 20 * time.Second
)

type evidence struct {
	confirmed, polls, reserved int
	last                       pt.StatusObservation
	fault                      bool
	err                        error
}

// On this exact model, status 02 with only the reserved 00/04 bit has also
// occurred during physically verified prints. Keep the raw observation and
// keep listening. It cannot confirm a page or erase a real device error.
func reservedReport(s pt.Status) bool {
	return s.ModelCode == 0x68 && s.Type == pt.StatusError && s.ErrorInfo1 == 0 && s.ErrorInfo2 == 4 && len(s.Errors) == 0
}

// A queued job may arrive while the printer is still finishing an earlier
// strip. Only open the print connection after observing a clean ready state.
func waitReady(ctx context.Context, provider pt.StatusProvider, current pt.StatusObservation, media pt.Media) (pt.StatusObservation, string) {
	waitCtx, cancel := context.WithTimeout(ctx, readyWait)
	defer cancel()
	for {
		s := current.Status
		reserved := reservedReport(s)
		problem := statusProblem(s)
		switch {
		case s.ModelCode != 0x68:
			return current, "Unexpected printer model."
		case !reserved && problem != "":
			return current, problem
		case s.Type == pt.StatusTurnedOff:
			return current, "Printer is turned off."
		case s.MediaKind != media.Kind || s.MediaWidthMM != media.ProtocolWidthMM:
			return current, "Load the selected width of laminated TZe tape."
		case s.TapeColor == 0xf0 || s.TapeColor == 0xf1 || s.TapeColor == 0xff:
			return current, "This cassette cannot be cut with the selected label settings."
		case !reserved && s.Phase == pt.PhaseEditing && s.PhaseNumber == 0:
			return current, ""
		case !reserved && s.Phase != pt.PhasePrinting:
			return current, "Printer is not ready to receive another job."
		}
		next, err := provider.Next(waitCtx)
		if err != nil {
			return current, "Could not confirm the printer was ready for the next job."
		}
		current = next
	}
}

// SNMP exposes sampled status without a job ID. A reserved report between
// two identical completion readings does not create a second page acknowledgement.
func observe(ctx context.Context, provider pt.StatusProvider, before pt.StatusObservation, pages int, submitted *atomic.Int32) evidence {
	e := evidence{last: before}
	alreadyCompleted := before.Status.Type == pt.StatusCompleted
	for e.confirmed < pages {
		current, err := provider.Next(ctx)
		if err != nil {
			e.err = err
			break
		}
		e.polls++
		e.last = current
		if current.Status.ModelCode != 0x68 {
			e.fault, e.err = true, errors.New("Status came from an unexpected printer.")
			break
		}
		if reservedReport(current.Status) {
			e.reserved++
			continue
		}
		if problem := statusProblem(current.Status); problem != "" {
			e.fault, e.err = true, errors.New(problem)
			break
		}
		if current.Status.Type == pt.StatusTurnedOff {
			e.fault, e.err = true, errors.New("Printer turned off during printing.")
			break
		}
		completed := current.Status.Type == pt.StatusCompleted
		if completed && !alreadyCompleted && e.confirmed < int(submitted.Load()) {
			e.confirmed++
		}
		alreadyCompleted = completed
	}
	return e
}

// Keep accurate partial-write counts even when a TCP write returns n>0 and
// an error. Replaying any prefix can duplicate a physical label.
type countedConnection struct {
	pt.Connection
	bytes int
}

func (c *countedConnection) Write(ctx context.Context, p []byte) (int, error) {
	// Each progressing chunk gets a fresh, bounded write deadline. Never
	// replay a chunk that timed out after transferring some of its bytes.
	if len(p) > writeChunk {
		p = p[:writeChunk]
	}
	n, err := c.Connection.Write(ctx, p)
	c.bytes += n
	return n, err
}

func send(ctx context.Context, conn pt.Connection, provider pt.StatusProvider, before pt.StatusObservation, pages [][]byte) (pt.JobResult, evidence, error) {
	result := pt.JobResult{PagesPlanned: len(pages)}
	for _, page := range pages {
		result.BytesEncoded += len(page)
	}
	counted := &countedConnection{Connection: conn}
	closeStream := sync.OnceValue(conn.Close)
	monitor, cancel := context.WithCancel(ctx)
	defer cancel()
	writeCtx, stopWrites := context.WithCancel(ctx)
	defer stopWrites()
	var submitted atomic.Int32
	observations := make(chan evidence, 1)
	var writeErr error
	for i, page := range pages {
		start := counted.bytes
		writeErr = pt.WriteAll(writeCtx, counted, page)
		if counted.bytes-start == len(page) {
			result.PagesSent++
			submitted.Store(int32(result.PagesSent))
			if i == 0 {
				go func() {
					e := observe(monitor, provider, before, len(pages), &submitted)
					if e.fault {
						stopWrites()
						// Closing TCP unblocks a Write already waiting in the kernel.
						// Bytes it accepted before closure still count as submitted.
						closeStream()
					}
					observations <- e
				}()
			}
		}
		if writeErr != nil {
			break
		}
	}
	// End the 9100 stream as soon as the last page has been submitted. The
	// independent SNMP monitor can keep running after the TCP port is closed.
	closeErr := closeStream()
	result.BytesSent = counted.bytes
	if writeErr == nil {
		writeErr = closeErr
	}
	if writeErr != nil {
		cancel()
	} else {
		tail := time.AfterFunc(confirmationTail, cancel)
		defer tail.Stop()
	}
	e := evidence{last: before}
	if result.PagesSent > 0 {
		e = <-observations
	}
	result.PagesConfirmed = e.confirmed
	if writeErr != nil {
		result.Completion = pt.Indeterminate
		return result, e, writeErr
	}
	switch {
	case e.fault:
		result.Completion = pt.Indeterminate
	case e.confirmed == len(pages) && e.err == nil:
		result.Completion = pt.Completed
	default:
		result.Completion = pt.SentUnconfirmed
	}
	return result, e, e.err
}

// pt.DialTCP reuses NetworkConfig.Timeout for every subsequent Write.
// The short-lived dial context bounds connection setup separately.
func openPrintConnection(ctx context.Context, address string, port uint16) (pt.Connection, error) {
	dialCtx, cancel := context.WithTimeout(ctx, connectTimeout)
	defer cancel()
	return pt.DialTCP(dialCtx, pt.NetworkConfig{Address: address, Port: port, Timeout: writeTimeout})
}

func main() {
	var r Request
	if json.NewDecoder(io.LimitReader(os.Stdin, 8<<20)).Decode(&r) != nil {
		fail("Invalid bridge request")
	}
	if r.Action != "status" && r.Action != "print" && r.Action != "prepare" {
		fail("Unsupported operation")
	}
	if r.Action != "status" && (len(r.Images) < 1 || len(r.Images) > 50 || (r.Tape != 18 && r.Tape != 24)) {
		fail("Choose 1 to 50 labels and 18 or 24 mm TZe tape")
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(30+12*len(r.Images))*time.Second)
	defer cancel()
	profile, _ := pt.LookupModel(pt.ModelPTP750W)
	var pages [][]byte
	var media pt.Media
	if r.Action != "status" {
		media, _ = pt.TZe(float64(r.Tape))
		var err error
		pages, err = preparePages(ctx, r, profile, media)
		if err != nil {
			fail(err.Error())
		}
		if r.Action == "prepare" {
			total := 0
			for _, page := range pages {
				total += len(page)
			}
			output(map[string]any{"state": "prepared", "bytes": total, "manifest": map[string]any{"Pages": len(pages), "Finishing": r.Finishing}})
			return
		}
	}
	if len(os.Args) != 2 {
		fail("Printer configuration unavailable")
	}
	raw, err := os.ReadFile(os.Args[1])
	if err != nil {
		fail("Printer configuration unavailable")
	}
	var c Config
	if json.Unmarshal(raw, &c) != nil {
		fail("Invalid printer configuration")
	}
	if ip := net.ParseIP(c.Address); ip == nil || !ip.IsPrivate() {
		fail("Printer must use an operator configured private IP address")
	}
	if c.Community == "" {
		c.Community = "public"
	}
	provider, err := pt.NewSNMPStatusProvider(profile, pt.SNMPConfig{Target: c.Address, Version: pt.SNMPVersion2c, Community: c.Community, Timeout: 3 * time.Second})
	if err != nil {
		fail("Printer status connection unavailable. No print data sent.")
	}
	defer provider.Close()
	status := &pacedStatus{StatusProvider: provider, interval: 500 * time.Millisecond}
	before, err := status.Snapshot(ctx)
	if err != nil {
		fail("Printer status unavailable. Check its power and connection. No print data sent.")
	}
	if before.Status.ModelCode != 0x68 {
		fail("Unexpected printer model. No print data sent.")
	}
	out := map[string]any{"state": "observed", "status": before, "detail": statusDetail(before.Status)}
	if r.Action == "status" {
		output(out)
		return
	}
	before, problem := waitReady(ctx, status, before, media)
	out["status"] = before
	if problem != "" {
		out["state"], out["detail"], out["status_detail"] = "failed", "No print data sent. "+problem, problem
		output(out)
		return
	}
	conn, err := openPrintConnection(ctx, c.Address, 0)
	if err != nil {
		fail("Printer connection unavailable. No print data sent.")
	}
	result, e, err := send(ctx, conn, status, before, pages)
	state, detail, reason := printOutcome(result, e, err)
	diagnostics := map[string]any{
		"BytesEncoded": result.BytesEncoded, "BytesSent": result.BytesSent, "PagesPlanned": result.PagesPlanned, "PagesSent": result.PagesSent,
		"PagesConfirmed": result.PagesConfirmed, "Completion": result.Completion, "Polls": e.polls,
		"StatusType": byte(e.last.Status.Type), "ErrorBytes": []int{int(e.last.Status.ErrorInfo1), int(e.last.Status.ErrorInfo2)},
		"Reason": reason, "ReservedReports": e.reserved,
	}
	if e.reserved > 0 {
		diagnostics["ReservedStatus"] = "02/00/04"
	}
	// Keep the original transport cause available to the private worker
	// record. The household API projects its own message from the result.
	if err != nil && (reason == "transfer_timeout" || reason == "transfer_error") {
		detail += " " + err.Error()
	}
	out = map[string]any{"state": state, "detail": detail, "status": e.last, "status_detail": statusDetail(e.last.Status),
		"result": diagnostics}
	output(out)
}

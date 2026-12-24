// Package controllog writes one line about a control connection, so that a
// request which failed or was slow can be placed on the asking side or on the
// answering side (#2668).  It only logs.
//
// A line is "control-log <kind> <one JSON object>".  The daemon reads these
// lines from stderr and drops any that do not have exactly this shape
// (forwarding/policy.py).  The request id is hashed, and no key, address,
// account or message text is taken.
//
// The work is split.  Here the op and the code are bounded in form only, so
// that a line always fits: a code that is not [A-Z0-9_]{1,64} is written as
// OTHER.  Which ops and codes may reach the log is decided by the daemon's
// lists (CONTROL_OPS, SIDECAR_CODES and ALL_CODES), the one gate to it.  A code
// of the right form from the other device therefore does appear on stderr.
//
// Writing never delays a request: lines go to a bounded queue with one writer,
// which exists only while the queue is not empty.  A Log writes at most 60
// lines per window and then one line with the number left out; the engine keeps
// one Log for the whole process.  All methods accept a nil receiver.
//
// Asking follows a request this device sends (Ask before the dial, Wrap after
// it, Done with "" for success). Answering follows one accepted connection
// (Serve, Wrap, Request with what Parse said, Done); it takes the code from the
// last frame this device wrote and does not copy the op of a refused request.
// A dm-roster that succeeded quickly has no line: there is one per message.
// Tune replaces the window and the slow threshold before a Log is in use.
//
// A failure is never written as OK: an "error" frame, or a failed request, whose
// code is empty or "OK" is written as OTHER.
//
// The queue holds at most 128 lines, the one being written included.  Lines left
// out are one pending number, not queue entries, however many windows pass while
// the sink is stuck; the writer turns it into a line when the queue is empty.
package controllog

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net"
	"regexp"
	"sync"
	"time"
)

const (
	prefix     = "control-log "
	lineBudget = 60
	queueLimit = 128
)

var (
	opShape   = regexp.MustCompile(`^[a-z0-9-]{1,32}$`)
	codeShape = regexp.MustCompile(`^[A-Z0-9_]{1,64}$`)
)

type Log struct {
	logf         func(string, ...any)
	window, slow time.Duration

	mu            sync.Mutex
	since         time.Time
	count, left   int
	queue         []string
	writing       bool
	reportPending bool
	due           bool
}

func New(logf func(string, ...any)) *Log {
	if logf == nil {
		return nil
	}
	return &Log{logf: logf, window: time.Minute, slow: 2 * time.Second}
}

func (l *Log) Tune(window, slow time.Duration) { l.window, l.slow = window, slow }

func (l *Log) emit(kind string, value any) {
	data, err := json.Marshal(value)
	if err != nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	now := time.Now()
	if now.Sub(l.since) >= l.window {
		l.reportLocked()
		l.since, l.count = now, 0
	}
	if l.count >= lineBudget || len(l.queue) >= queueLimit {
		l.left++
		if !l.reportPending {
			l.reportPending = true
			time.AfterFunc(l.window-now.Sub(l.since), func() {
				l.mu.Lock()
				defer l.mu.Unlock()
				l.reportPending = false
				l.reportLocked()
			})
		}
		return
	}
	l.count++
	l.queueLocked(prefix + kind + " " + string(data))
}

func (l *Log) reportLocked() {
	if l.left > 0 {
		l.due = true
		l.startLocked()
	}
}

func (l *Log) queueLocked(line string) {
	l.queue = append(l.queue, line)
	l.startLocked()
}

func (l *Log) startLocked() {
	if !l.writing {
		l.writing = true
		go l.write()
	}
}

func (l *Log) write() {
	for {
		l.mu.Lock()
		var line string
		queued := len(l.queue) > 0
		switch {
		case queued:
			line = l.queue[0]
		case l.due && l.left > 0:
			data, _ := json.Marshal(struct {
				Count int `json:"count"`
			}{l.left})
			line = prefix + "omitted " + string(data)
			l.left, l.due = 0, false
		default:
			l.writing, l.due = false, false
			l.mu.Unlock()
			return
		}
		l.mu.Unlock()
		l.logf("%s", line)
		if queued {
			l.mu.Lock()
			l.queue = l.queue[1:]
			l.mu.Unlock()
		}
	}
}

func shortID(requestID string) string {
	if requestID == "" {
		return ""
	}
	sum := sha256.Sum256([]byte(requestID))
	return hex.EncodeToString(sum[:4])
}

func boundedOp(op string) string {
	if opShape.MatchString(op) {
		return op
	}
	return "invalid"
}

func boundedCode(code string) string {
	if code == "" {
		return "OK"
	}
	if codeShape.MatchString(code) {
		return code
	}
	return "OTHER"
}

type Asking struct {
	net.Conn
	log           *Log
	op, id, stage string
	start         time.Time
	dial          time.Duration
	received      int
}

type askingLine struct {
	Op            string `json:"op"`
	ID            string `json:"id"`
	Stage         string `json:"stage"`
	DialMs        int64  `json:"dialMs"`
	TotalMs       int64  `json:"totalMs"`
	BytesReceived int    `json:"bytesReceived"`
	Code          string `json:"code"`
}

func (l *Log) Ask(op, requestID string) *Asking {
	if l == nil {
		return nil
	}
	return &Asking{log: l, op: boundedOp(op), id: shortID(requestID), stage: "dial", start: time.Now()}
}

func (a *Asking) Wrap(conn net.Conn) net.Conn {
	if a == nil {
		return conn
	}
	a.Conn, a.stage, a.dial = conn, "send", time.Since(a.start)
	return a
}

func (a *Asking) Write(p []byte) (int, error) {
	a.stage = "send"
	return a.Conn.Write(p)
}

func (a *Asking) Read(p []byte) (int, error) {
	a.stage = "reply"
	n, err := a.Conn.Read(p)
	a.received += n
	return n, err
}

func (a *Asking) Done(code string) {
	if a == nil {
		return
	}
	total := time.Since(a.start)
	if code == "" && total < a.log.slow {
		return
	}
	dial := a.dial
	if a.stage == "dial" {
		dial = total
	}
	a.log.emit("request", askingLine{a.op, a.id, a.stage, dial.Milliseconds(), total.Milliseconds(), a.received, boundedCode(code)})
}

type Answering struct {
	net.Conn
	log                     *Log
	op, id, code            string
	start, framed, answered time.Time
	unwritable              bool
}

type answeringLine struct {
	Op       string `json:"op"`
	ID       string `json:"id"`
	FrameMs  int64  `json:"frameMs"`
	AnswerMs int64  `json:"answerMs"`
	Code     string `json:"code"`
}

func (l *Log) Serve() *Answering {
	if l == nil {
		return nil
	}
	return &Answering{log: l, op: "none", start: time.Now()}
}

func (s *Answering) Wrap(conn net.Conn) net.Conn {
	if s == nil {
		return conn
	}
	s.Conn = conn
	return s
}

func (s *Answering) Read(p []byte) (int, error) {
	n, err := s.Conn.Read(p)
	if s.framed.IsZero() && bytes.IndexByte(p[:n], '\n') >= 0 {
		s.framed = time.Now()
	}
	return n, err
}

func (s *Answering) Write(p []byte) (int, error) {
	n, err := s.Conn.Write(p)
	s.answered = time.Now()
	s.unwritable = err != nil
	var frame struct {
		Event string `json:"event"`
		Code  string `json:"code"`
	}
	if json.Unmarshal(p, &frame) == nil {
		s.code = boundedCode(frame.Code)
		if frame.Event == "error" && s.code == "OK" {
			s.code = "OTHER"
		}
	}
	return n, err
}

func (s *Answering) Request(op, requestID string, refused error) {
	if s == nil {
		return
	}
	s.id = shortID(requestID)
	if refused != nil {
		s.op = "invalid"
		return
	}
	s.op = boundedOp(op)
}

func (s *Answering) Done() {
	if s == nil {
		return
	}
	end := time.Now()
	frame, answer, code := end.Sub(s.start), time.Duration(0), "incomplete"
	if !s.framed.IsZero() {
		frame, code = s.framed.Sub(s.start), "unanswered"
		if !s.answered.IsZero() {
			end, code = s.answered, s.code
		}
		answer = end.Sub(s.framed)
	}
	if s.unwritable {
		code = "unwritable"
	}
	if s.op == "dm-roster" && code == "OK" && frame+answer < s.log.slow {
		return
	}
	s.log.emit("served", answeringLine{s.op, s.id, frame.Milliseconds(), answer.Milliseconds(), code})
}

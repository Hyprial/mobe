// Concurrent, non-reusing client and stream handle tables. Handles carry their
// kind and an independent per-kind monotonic generation, so one kind's allocation
// never changes another kind's unissued handles into retired handles. Retirement
// needs no tombstone map and ABA reuse is impossible. Close marks entries before
// releasing the registry lock, initiates every stream close, then calls native
// Close before waiting for in-flight I/O so a pending Read can be woken by native
// teardown. The server reservation is retained until teardown has completed.
// Opening publishes only a server-key reservation until the native client is
// ready. Each stream permits
// one read and one write in parallel, rejects same-direction overlap so deadlines
// cannot replace one another, and still permits close to cancel both directions.
// A same-key rebuild uses a one-second compatibility buffer after native
// teardown, measured against the local forced-relay reopen scenario. This does
// not establish the underlying network cause or a guarantee for other networks.
// The buffer shares the caller's total Open timeout, and a one-shot timer removes
// expired server entries without a persistent cleanup goroutine. Final Close is
// never extended by the buffer.
package main

import (
	"context"
	"errors"
	"io"
	"net"
	"os"
	"sync"
	"time"
)

type Code int32

const (
	CodeOK Code = iota
	CodeInvalidArgument
	CodeInvalidHandle
	CodeClosed
	CodeTimeout
	CodeEOF
	CodeTransport
	CodeKeyMismatch
	CodeBusy
	CodeUnsupported
	CodeBufferTooSmall
)

const (
	clientKind           uint64 = 1
	streamKind           uint64 = 2
	maxHandleIndex              = uint64(1)<<62 - 1
	maxIOTimeout                = 5 * time.Minute
	serverReconnectDelay        = time.Second
)

type codedError struct {
	code Code
	err  error
}

func (e *codedError) Error() string { return e.err.Error() }
func (e *codedError) Unwrap() error { return e.err }

func withCode(code Code, err error) error {
	if err == nil {
		return nil
	}
	return &codedError{code: code, err: err}
}

func statusForError(err error) Code {
	if err == nil {
		return CodeOK
	}
	var coded *codedError
	if errors.As(err, &coded) {
		return coded.code
	}
	if errors.Is(err, errKeyMismatch) {
		return CodeKeyMismatch
	}
	if errors.Is(err, errModeBusy) {
		return CodeBusy
	}
	if errors.Is(err, context.DeadlineExceeded) || errors.Is(err, os.ErrDeadlineExceeded) {
		return CodeTimeout
	}
	var networkError net.Error
	if errors.As(err, &networkError) && networkError.Timeout() {
		return CodeTimeout
	}
	if errors.Is(err, io.EOF) {
		return CodeEOF
	}
	if errors.Is(err, net.ErrClosed) {
		return CodeClosed
	}
	return CodeTransport
}

type clientTransport interface {
	Dial(context.Context, uint16) (net.Conn, error)
	Close() error
}

type openFunc func(Config) (clientTransport, string, Code)

type clientHandle struct {
	id          uint64
	serverKey   string
	public      string
	native      clientTransport
	mu          sync.Mutex
	closing     bool
	inFlight    sync.WaitGroup
	nextDial    uint64
	dialCancels map[uint64]context.CancelFunc
	done        chan struct{}
	closeResult Code
}

type streamDirection uint8

const (
	streamRead streamDirection = iota
	streamWrite
)

type streamHandle struct {
	id            uint64
	owner         uint64
	conn          net.Conn
	mu            sync.Mutex
	closing       bool
	readActive    bool
	writeActive   bool
	inFlight      sync.WaitGroup
	done          chan struct{}
	closeFinished chan struct{}
	finishOnce    sync.Once
	closeResult   Code
}

type Registry struct {
	mu          sync.Mutex
	next        [3]uint64
	clients     map[uint64]*clientHandle
	streams     map[uint64]*streamHandle
	byServer    map[string]*clientHandle
	reopenAfter map[string]time.Time
	reopenDelay time.Duration
	open        openFunc
}

func NewRegistry() *Registry {
	registry := newRegistry(func(config Config) (clientTransport, string, Code) {
		client, err := Open(config)
		if err != nil {
			return nil, "", statusForError(err)
		}
		return client, client.ServerPublic(), CodeOK
	})
	registry.reopenDelay = serverReconnectDelay
	return registry
}

func newRegistry(open openFunc) *Registry {
	return &Registry{
		clients: make(map[uint64]*clientHandle), streams: make(map[uint64]*streamHandle),
		byServer: make(map[string]*clientHandle), reopenAfter: make(map[string]time.Time), open: open,
	}
}

func (r *Registry) allocateLocked(kind uint64) (uint64, Code) {
	if kind != clientKind && kind != streamKind {
		return 0, CodeInvalidHandle
	}
	if r.next[kind] >= maxHandleIndex {
		return 0, CodeBusy
	}
	r.next[kind]++
	return r.next[kind]<<2 | kind, CodeOK
}

func (r *Registry) retiredLocked(id, kind uint64) bool {
	if kind != clientKind && kind != streamKind {
		return false
	}
	return id&3 == kind && id>>2 > 0 && id>>2 <= r.next[kind]
}

func (r *Registry) OpenClient(config Config) (uint64, string, Code) {
	if config.Address == "" || config.ClientPrivate == "" || config.ExpectedServerPublic == "" || config.Timeout <= 0 || config.Timeout > maxIOTimeout {
		return 0, "", CodeInvalidArgument
	}
	deadline := time.Now().Add(config.Timeout)
	r.mu.Lock()
	if _, exists := r.byServer[config.ExpectedServerPublic]; exists {
		r.mu.Unlock()
		return 0, "", CodeBusy
	}
	entry := &clientHandle{
		serverKey:   config.ExpectedServerPublic,
		dialCancels: make(map[uint64]context.CancelFunc), done: make(chan struct{}),
	}
	r.byServer[entry.serverKey] = entry
	reopenWait := time.Until(r.reopenAfter[entry.serverKey])
	r.mu.Unlock()
	if reopenWait > 0 {
		wait := min(reopenWait, time.Until(deadline))
		if wait > 0 {
			timer := time.NewTimer(wait)
			<-timer.C
		}
	}
	remaining := time.Until(deadline)
	if remaining <= 0 {
		r.mu.Lock()
		delete(r.byServer, entry.serverKey)
		r.mu.Unlock()
		return 0, "", CodeTimeout
	}
	config.Timeout = remaining
	native, public, code := r.open(config)
	if code != CodeOK {
		r.mu.Lock()
		delete(r.byServer, entry.serverKey)
		delete(r.reopenAfter, entry.serverKey)
		r.mu.Unlock()
		return 0, "", code
	}
	r.mu.Lock()
	delete(r.reopenAfter, entry.serverKey)
	id, code := r.allocateLocked(clientKind)
	if code == CodeOK {
		entry.id = id
		entry.native = native
		entry.public = public
		r.clients[id] = entry
	}
	r.mu.Unlock()
	if code != CodeOK {
		_ = native.Close()
		r.mu.Lock()
		delete(r.byServer, entry.serverKey)
		r.mu.Unlock()
		return 0, "", code
	}
	return id, public, CodeOK
}

func (r *Registry) ServerPublic(id uint64) (string, Code) {
	r.mu.Lock()
	defer r.mu.Unlock()
	entry := r.clients[id]
	if entry == nil {
		if r.retiredLocked(id, clientKind) {
			return "", CodeClosed
		}
		return "", CodeInvalidHandle
	}
	entry.mu.Lock()
	defer entry.mu.Unlock()
	if entry.closing {
		return "", CodeClosed
	}
	return entry.public, CodeOK
}

func (c *clientHandle) beginDial(cancel context.CancelFunc) (uint64, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closing {
		return 0, false
	}
	c.nextDial++
	c.dialCancels[c.nextDial] = cancel
	c.inFlight.Add(1)
	return c.nextDial, true
}

func (c *clientHandle) endDial(id uint64) {
	c.mu.Lock()
	delete(c.dialCancels, id)
	c.mu.Unlock()
	c.inFlight.Done()
}

func (c *clientHandle) cancelDials() {
	c.mu.Lock()
	cancels := make([]context.CancelFunc, 0, len(c.dialCancels))
	for _, cancel := range c.dialCancels {
		cancels = append(cancels, cancel)
	}
	c.mu.Unlock()
	for _, cancel := range cancels {
		cancel()
	}
}

func (s *streamHandle) begin(direction streamDirection) Code {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closing {
		return CodeClosed
	}
	if direction == streamRead && s.readActive || direction == streamWrite && s.writeActive {
		return CodeBusy
	}
	if direction == streamRead {
		s.readActive = true
	} else {
		s.writeActive = true
	}
	s.inFlight.Add(1)
	return CodeOK
}

func (s *streamHandle) end(direction streamDirection) {
	s.mu.Lock()
	if direction == streamRead {
		s.readActive = false
	} else {
		s.writeActive = false
	}
	s.mu.Unlock()
	s.inFlight.Done()
}

func (r *Registry) Ping(id uint64, timeout time.Duration) Code {
	if timeout <= 0 || timeout > maxIOTimeout {
		return CodeInvalidArgument
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	r.mu.Lock()
	client := r.clients[id]
	if client == nil {
		code := CodeInvalidHandle
		if r.retiredLocked(id, clientKind) {
			code = CodeClosed
		}
		r.mu.Unlock()
		return code
	}
	pinger, ok := client.native.(interface{ Ping(context.Context) error })
	if !ok {
		r.mu.Unlock()
		return CodeUnsupported
	}
	pingID, ok := client.beginDial(cancel)
	if !ok {
		r.mu.Unlock()
		return CodeClosed
	}
	r.mu.Unlock()
	defer client.endDial(pingID)
	return statusForError(pinger.Ping(ctx))
}

func (r *Registry) Dial(clientID uint64, port uint16, timeout time.Duration) (uint64, Code) {
	if timeout <= 0 || timeout > maxIOTimeout {
		return 0, CodeInvalidArgument
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	r.mu.Lock()
	client := r.clients[clientID]
	if client == nil {
		code := CodeInvalidHandle
		if r.retiredLocked(clientID, clientKind) {
			code = CodeClosed
		}
		r.mu.Unlock()
		return 0, code
	}
	dialID, ok := client.beginDial(cancel)
	if !ok {
		r.mu.Unlock()
		return 0, CodeClosed
	}
	r.mu.Unlock()
	defer client.endDial(dialID)
	connection, err := client.native.Dial(ctx, port)
	if err != nil {
		return 0, statusForError(err)
	}
	r.mu.Lock()
	id, code := r.allocateLocked(streamKind)
	if code == CodeOK {
		entry := &streamHandle{id: id, owner: clientID, conn: connection, done: make(chan struct{}), closeFinished: make(chan struct{})}
		r.streams[id] = entry
	}
	r.mu.Unlock()
	if code != CodeOK {
		_ = connection.Close()
		return 0, code
	}
	return id, CodeOK
}

func (r *Registry) acquireStream(id uint64, direction streamDirection) (*streamHandle, Code) {
	r.mu.Lock()
	defer r.mu.Unlock()
	entry := r.streams[id]
	if entry == nil {
		if r.retiredLocked(id, streamKind) {
			return nil, CodeClosed
		}
		return nil, CodeInvalidHandle
	}
	if code := entry.begin(direction); code != CodeOK {
		return nil, code
	}
	return entry, CodeOK
}

func (r *Registry) Read(id uint64, buffer []byte, timeout time.Duration) (int, Code) {
	if len(buffer) == 0 || timeout <= 0 || timeout > maxIOTimeout {
		return 0, CodeInvalidArgument
	}
	entry, code := r.acquireStream(id, streamRead)
	if code != CodeOK {
		return 0, code
	}
	defer entry.end(streamRead)
	if err := entry.conn.SetReadDeadline(time.Now().Add(timeout)); err != nil {
		return 0, statusForError(err)
	}
	count, err := entry.conn.Read(buffer)
	if count > 0 {
		return count, CodeOK
	}
	return 0, statusForError(err)
}

func (r *Registry) Write(id uint64, data []byte, timeout time.Duration) (int, Code) {
	if len(data) == 0 || timeout <= 0 || timeout > maxIOTimeout {
		return 0, CodeInvalidArgument
	}
	entry, code := r.acquireStream(id, streamWrite)
	if code != CodeOK {
		return 0, code
	}
	defer entry.end(streamWrite)
	if err := entry.conn.SetWriteDeadline(time.Now().Add(timeout)); err != nil {
		return 0, statusForError(err)
	}
	written := 0
	for written < len(data) {
		count, err := entry.conn.Write(data[written:])
		written += count
		if err != nil {
			return written, statusForError(err)
		}
		if count == 0 {
			return written, CodeTransport
		}
	}
	return written, CodeOK
}

func (r *Registry) CloseWrite(id uint64) Code {
	entry, code := r.acquireStream(id, streamWrite)
	if code != CodeOK {
		return code
	}
	defer entry.end(streamWrite)
	closeWriter, ok := entry.conn.(interface{ CloseWrite() error })
	if !ok {
		return CodeUnsupported
	}
	return statusForError(closeWriter.CloseWrite())
}

func (r *Registry) CloseStream(id uint64) Code {
	return r.closeStream(id, true)
}

func (r *Registry) closeStream(id uint64, wait bool) Code {
	r.mu.Lock()
	entry := r.streams[id]
	if entry == nil {
		if r.retiredLocked(id, streamKind) {
			r.mu.Unlock()
			return CodeOK
		}
		r.mu.Unlock()
		return CodeInvalidHandle
	}
	entry.mu.Lock()
	if entry.closing {
		done := entry.done
		entry.mu.Unlock()
		r.mu.Unlock()
		if wait {
			<-done
			return entry.closeResult
		}
		return CodeOK
	}
	entry.closing = true
	entry.mu.Unlock()
	r.mu.Unlock()
	entry.closeResult = statusForError(entry.conn.Close())
	close(entry.closeFinished)
	if !wait {
		return entry.closeResult
	}
	r.finishStreamClose(entry)
	return entry.closeResult
}

func (r *Registry) finishStreamClose(entry *streamHandle) {
	entry.finishOnce.Do(func() {
		<-entry.closeFinished
		entry.inFlight.Wait()
		r.mu.Lock()
		if r.streams[entry.id] == entry {
			delete(r.streams, entry.id)
		}
		r.mu.Unlock()
		close(entry.done)
	})
}

func (r *Registry) CloseClient(id uint64) Code {
	r.mu.Lock()
	entry := r.clients[id]
	if entry == nil {
		if r.retiredLocked(id, clientKind) {
			r.mu.Unlock()
			return CodeOK
		}
		r.mu.Unlock()
		return CodeInvalidHandle
	}
	entry.mu.Lock()
	if entry.closing {
		done := entry.done
		entry.mu.Unlock()
		r.mu.Unlock()
		<-done
		return entry.closeResult
	}
	if entry.native == nil {
		entry.mu.Unlock()
		r.mu.Unlock()
		return CodeBusy
	}
	entry.closing = true
	entry.mu.Unlock()
	r.mu.Unlock()
	entry.cancelDials()
	entry.inFlight.Wait()
	r.mu.Lock()
	var streamIDs []uint64
	var streams []*streamHandle
	for streamID, stream := range r.streams {
		if stream.owner == id {
			streamIDs = append(streamIDs, streamID)
			streams = append(streams, stream)
		}
	}
	r.mu.Unlock()
	result := CodeOK
	for _, streamID := range streamIDs {
		if code := r.closeStream(streamID, false); code != CodeOK && result == CodeOK {
			result = code
		}
	}
	if code := statusForError(entry.native.Close()); code != CodeOK && result == CodeOK {
		result = code
	}
	for _, stream := range streams {
		r.finishStreamClose(stream)
		if stream.closeResult != CodeOK && result == CodeOK {
			result = stream.closeResult
		}
	}
	entry.closeResult = result
	r.mu.Lock()
	delete(r.clients, id)
	if r.reopenDelay > 0 {
		serverKey := entry.serverKey
		expires := time.Now().Add(r.reopenDelay)
		r.reopenAfter[serverKey] = expires
		time.AfterFunc(r.reopenDelay, func() {
			r.mu.Lock()
			if current, exists := r.reopenAfter[serverKey]; exists && current.Equal(expires) {
				delete(r.reopenAfter, serverKey)
			}
			r.mu.Unlock()
		})
	}
	if r.byServer[entry.serverKey] == entry {
		delete(r.byServer, entry.serverKey)
	}
	r.mu.Unlock()
	close(entry.done)
	return result
}

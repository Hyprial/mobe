// WP5 C ABI boundary. All text and payload pointers are copied or used only for
// the duration of the synchronous call; neither the registry nor a goroutine keeps
// caller memory. Public results are stable status codes and integer handles only,
// so native errors, private keys and secret Tailcat addresses cannot cross the ABI.
// DiagnosticRecord synchronously snapshots this process, strips every call
// argument value before JSON serialization, and uses descriptor-checked private
// JSONL files; it starts no background observer or external service.
package main

import "C"

import (
	"encoding/json"
	"errors"
	"runtime"
	"time"
	"unsafe"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/mobile/internal/diagnostic"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/mobile/internal/platform"
)

const maxABIBuffer = 16 << 20

var defaultRegistry = NewRegistry()

//export MobeTailcatSetInterfaces
func MobeTailcatSetInterfaces(payload *C.char) C.int {
	if payload == nil {
		return C.int(CodeInvalidArgument)
	}
	if err := platform.SetInterfaces(C.GoString(payload)); err != nil {
		if errors.Is(err, platform.ErrUnsupported) {
			return C.int(CodeUnsupported)
		}
		return C.int(CodeInvalidArgument)
	}
	return C.int(CodeOK)
}

type diagnosticRecord struct {
	Stage   string `json:"stage"`
	Clients int    `json:"clients"`
	Streams int    `json:"streams"`
	Stack   string `json:"stack"`
}

func diagnosticSnapshot(stage string) ([]byte, error) {
	buffer := make([]byte, 64<<10)
	for {
		count := runtime.Stack(buffer, true)
		if count < len(buffer) {
			stack, err := diagnostic.SanitizeStack(string(buffer[:count]))
			if err != nil {
				return nil, err
			}
			defaultRegistry.mu.Lock()
			record := diagnosticRecord{Stage: stage, Clients: len(defaultRegistry.clients), Streams: len(defaultRegistry.streams), Stack: stack}
			defaultRegistry.mu.Unlock()
			return json.Marshal(record)
		}
		if len(buffer) >= maxABIBuffer {
			return nil, errors.New("diagnostic stack exceeds buffer limit")
		}
		buffer = make([]byte, len(buffer)*2)
	}
}

func validDiagnosticStage(stage string) bool {
	if stage == "" || len(stage) > 64 {
		return false
	}
	for _, char := range []byte(stage) {
		if char >= 'a' && char <= 'z' || char >= '0' && char <= '9' || char == '_' || char == '-' {
			continue
		}
		return false
	}
	return true
}

//export MobeTailcatDiagnosticPing
func MobeTailcatDiagnosticPing(client C.ulonglong, timeoutMS C.uint) C.int {
	timeout, ok := abiTimeout(timeoutMS)
	if !ok {
		return C.int(CodeInvalidArgument)
	}
	return C.int(defaultRegistry.Ping(uint64(client), timeout))
}

//export MobeTailcatDiagnosticRecord
func MobeTailcatDiagnosticRecord(path, stage *C.char) C.int {
	if path == nil || stage == nil {
		return C.int(CodeInvalidArgument)
	}
	return C.int(writeDiagnosticRecord(C.GoString(path), C.GoString(stage)))
}

func writeDiagnosticRecord(filename, stage string) Code {
	if filename == "" || len(filename) > 4096 || !validDiagnosticStage(stage) {
		return CodeInvalidArgument
	}
	payload, err := diagnosticSnapshot(stage)
	if err != nil {
		return CodeTransport
	}
	if err := diagnostic.AppendFile(filename, payload); err != nil {
		if errors.Is(err, diagnostic.ErrUnsupported) {
			return CodeUnsupported
		}
		return CodeTransport
	}
	return CodeOK
}

func abiTimeout(milliseconds C.uint) (time.Duration, bool) {
	if milliseconds == 0 || milliseconds > C.uint(maxIOTimeout/time.Millisecond) {
		return 0, false
	}
	return time.Duration(milliseconds) * time.Millisecond, true
}

//export MobeTailcatOpen
func MobeTailcatOpen(address, private, expected *C.char, forceDERP C.int, timeoutMS C.uint, outClient *C.ulonglong) C.int {
	if address == nil || private == nil || expected == nil || outClient == nil || (forceDERP != 0 && forceDERP != 1) {
		return C.int(CodeInvalidArgument)
	}
	timeout, ok := abiTimeout(timeoutMS)
	if !ok {
		return C.int(CodeInvalidArgument)
	}
	client, _, code := defaultRegistry.OpenClient(Config{
		Address: C.GoString(address), ClientPrivate: C.GoString(private), ExpectedServerPublic: C.GoString(expected),
		ForceDERP: forceDERP == 1, Timeout: timeout,
	})
	if code != CodeOK {
		return C.int(code)
	}
	*outClient = C.ulonglong(client)
	return C.int(CodeOK)
}

//export MobeTailcatServerPublic
func MobeTailcatServerPublic(client C.ulonglong, buffer *C.uchar, capacity C.size_t, outLength *C.size_t) C.int {
	if outLength == nil {
		return C.int(CodeInvalidArgument)
	}
	public, code := defaultRegistry.ServerPublic(uint64(client))
	if code != CodeOK {
		return C.int(code)
	}
	length := len(public)
	*outLength = C.size_t(length)
	if buffer == nil && capacity == 0 {
		return C.int(CodeOK)
	}
	if capacity < C.size_t(length) {
		return C.int(CodeBufferTooSmall)
	}
	if buffer == nil || length == 0 {
		return C.int(CodeInvalidArgument)
	}
	copy(unsafe.Slice((*byte)(unsafe.Pointer(buffer)), length), public)
	return C.int(CodeOK)
}

//export MobeTailcatDial
func MobeTailcatDial(client C.ulonglong, port C.uint, timeoutMS C.uint, outStream *C.ulonglong) C.int {
	if outStream == nil || port == 0 || port > 65535 {
		return C.int(CodeInvalidArgument)
	}
	timeout, ok := abiTimeout(timeoutMS)
	if !ok {
		return C.int(CodeInvalidArgument)
	}
	stream, code := defaultRegistry.Dial(uint64(client), uint16(port), timeout)
	if code != CodeOK {
		return C.int(code)
	}
	*outStream = C.ulonglong(stream)
	return C.int(CodeOK)
}

//export MobeTailcatRead
func MobeTailcatRead(stream C.ulonglong, buffer *C.uchar, capacity C.size_t, timeoutMS C.uint, outRead *C.size_t) C.int {
	if buffer == nil || outRead == nil || capacity == 0 || capacity > maxABIBuffer {
		return C.int(CodeInvalidArgument)
	}
	timeout, ok := abiTimeout(timeoutMS)
	if !ok {
		return C.int(CodeInvalidArgument)
	}
	count, code := defaultRegistry.Read(uint64(stream), unsafe.Slice((*byte)(unsafe.Pointer(buffer)), int(capacity)), timeout)
	*outRead = C.size_t(count)
	return C.int(code)
}

//export MobeTailcatWrite
func MobeTailcatWrite(stream C.ulonglong, data *C.uchar, length C.size_t, timeoutMS C.uint, outWritten *C.size_t) C.int {
	if data == nil || outWritten == nil || length == 0 || length > maxABIBuffer {
		return C.int(CodeInvalidArgument)
	}
	timeout, ok := abiTimeout(timeoutMS)
	if !ok {
		return C.int(CodeInvalidArgument)
	}
	payload := C.GoBytes(unsafe.Pointer(data), C.int(length))
	count, code := defaultRegistry.Write(uint64(stream), payload, timeout)
	*outWritten = C.size_t(count)
	return C.int(code)
}

//export MobeTailcatCloseWrite
func MobeTailcatCloseWrite(stream C.ulonglong) C.int {
	return C.int(defaultRegistry.CloseWrite(uint64(stream)))
}

//export MobeTailcatCloseStream
func MobeTailcatCloseStream(stream C.ulonglong) C.int {
	return C.int(defaultRegistry.CloseStream(uint64(stream)))
}

//export MobeTailcatCloseClient
func MobeTailcatCloseClient(client C.ulonglong) C.int {
	return C.int(defaultRegistry.CloseClient(uint64(client)))
}

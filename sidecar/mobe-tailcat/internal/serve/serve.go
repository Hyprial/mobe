// Package serve implements the protocol-v8 stdio lifecycle of
// `mobe-tailcat forward` (design doc §3.3): emit hello, consume
// newline-delimited JSON commands, emit events, and on stdin EOF or down
// shut everything down, emit exited, and return.
//
// Protocol violations (bad JSON, unknown op or field, wrong version) are
// answered with a BAD_REQUEST error event and the loop continues; only
// output failures and down/EOF end the process. Diagnostics go to the diag
// writer (stderr) and never contain secrets.
package serve

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/buildinfo"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/engine"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
)

const maxRequestLine = 1024 * 1024

// Run drives the forward protocol until down, EOF, or ctx cancellation.
// It always emits hello first and exited last.
func Run(ctx context.Context, input io.Reader, output io.Writer, diag io.Writer) error {
	writer := proto.NewWriter(output)
	if err := writer.Write(proto.Hello(buildinfo.SidecarVersion, buildinfo.TailcatCommit)); err != nil {
		return err
	}
	eng := &engine.Engine{}
	eng.MembershipChanged = func(id string, revision uint64, code string) {
		_ = writer.Write(proto.Event{V: proto.Version, Event: "membership-changed", TailnetID: id, Revision: &revision, Code: code})
		ready := eng.Readiness()
		_ = writer.Write(proto.Event{V: proto.Version, Event: "readiness", Readiness: &ready})
	}
	logf := func(format string, args ...any) {
		if diag != nil {
			fmt.Fprintf(diag, "mobe-tailcat: "+format+"\n", args...)
		}
	}

	descriptions := &admissionDescriptionBroker{writer: writer, pending: make(map[string]chan json.RawMessage)}
	eng.AdmissionDescription = descriptions.read
	eng.Logf = logf

	lines := make(chan []byte)
	scanErr := make(chan error, 1)
	go scanLines(input, lines, scanErr, descriptions.consume)

	shutdown := func() error {
		descriptions.stop()
		eng.Down()
		return writer.Write(proto.Exited())
	}

	for {
		select {
		case <-ctx.Done():
			return shutdown()
		case err := <-scanErr:
			if err == nil {
				return shutdown()
			}
			if werr := writer.Write(proto.Error(proto.CodeBadRequest, "invalid JSON-lines input")); werr != nil {
				eng.Down()
				return werr
			}
			return shutdown()
		case line := <-lines:
			if line == nil {
				if err := writer.Write(proto.Error("MEMBERSHIP_LIMIT_EXCEEDED", "Request line too large.")); err != nil {
					eng.Down()
					return err
				}
				continue
			}
			command, err := proto.ParseCommand(line)
			if err != nil {
				logf("rejected malformed request")
				event := proto.Error(proto.CodeBadRequest, "Invalid protocol-v8 request.")
				event.RequestID = parseErrorRequestID(line)
				var raw struct {
					V  int    `json:"v"`
					Op string `json:"op"`
				}
				if json.Unmarshal(line, &raw) == nil {
					event.Op = raw.Op
					if raw.V != proto.Version {
						event.Code = "SIDECAR_PROTOCOL_MISMATCH"
					}
				}
				if err := writer.Write(event); err != nil {
					eng.Down()
					return err
				}
				continue
			}
			if command.Op == "down" {
				return shutdown()
			}
			if descriptions.dispatchRoster(ctx, eng, command) {
				continue
			}
			if err := handle(ctx, eng, command, writer); err != nil {
				eng.Down()
				return err
			}
		}
	}
}

func parseErrorRequestID(line []byte) string {
	var raw map[string]json.RawMessage
	if err := json.Unmarshal(line, &raw); err != nil || raw == nil {
		return ""
	}
	var requestID string
	if err := json.Unmarshal(raw["requestId"], &requestID); err != nil ||
		requestID == "" || len(requestID) > proto.MaxRequestIDLength {
		return ""
	}
	return requestID
}

// handle executes one parsed command and writes its success or error
// event. A nil return means the loop continues.
func handle(ctx context.Context, eng *engine.Engine, command proto.Command, writer *proto.Writer) error {
	if command.OrgRead != nil {
		data, err := eng.OrgRead(ctx, *command.OrgRead)
		return writer.Write(boundedOrgResult(membershipResult(command.OrgReadResult(data), err)))
	}
	if command.Membership != nil || command.DM != nil {
		var data json.RawMessage
		var err error
		if dm := command.DM; dm != nil {
			data, err = eng.DirectMessage(ctx, command.Op, dm.Context, dm.Message, dm.Box)
		} else {
			data, err = eng.Membership(ctx, *command.Membership)
		}
		event := proto.Event{V: proto.Version, Event: "membership-result", RequestID: command.RequestID, Op: command.Op, Data: data}
		return writer.Write(membershipResult(event, err))
	}
	switch command.Op {
	case "up":
		if err := writer.Write(proto.State("Starting")); err != nil {
			return err
		}
		serverPublic, clientPublic, err := eng.Up(ctx, upConfig(command.Up))
		if err != nil {
			return writeError(writer, err, proto.CodeStartFailed, command.RequestID)
		}
		event := proto.RunningState(serverPublic, clientPublic, nil, eng.SlotIDs())
		event.DERPMapURL, event.DERPMapSource = eng.DERPMap()
		ready := eng.Readiness()
		event.Readiness = &ready
		return writeResponse(writer, event, command.RequestID)
	case "status":
		state, serverPublic, clientPublic, peers, telemetry := eng.Status()
		if state != "Running" {
			return writeResponse(writer, proto.State("Down"), command.RequestID)
		}
		event := proto.RunningState(
			serverPublic, clientPublic, toPeerMappings(peers), eng.SlotIDs(),
		)
		projected := toConnectionTelemetry(telemetry)
		event.ConnectionTelemetry = &projected
		event.DERPMapURL, event.DERPMapSource = eng.DERPMap()
		return writeResponse(writer, event, command.RequestID)
	case "map-peer":
		mapping, err := eng.MapPeer(command.Peer, command.Address, command.Port, command.Slot)
		if err != nil {
			return writeError(writer, err, proto.CodeInternal, command.RequestID)
		}
		return writeResponse(writer, proto.SlotMapped(mapping.Peer, mapping.Slot), command.RequestID)
	case "map-service", "unmap-service", "service-status":
		return handleService(eng, command, writer)
	case "unmap-peer":
		if err := eng.UnmapPeer(command.Peer); err != nil {
			return writeError(writer, err, proto.CodeInternal, command.RequestID)
		}
		return writeResponse(writer, proto.PeerUnmapped(command.Peer), command.RequestID)
	case "derive-client-key":
		clientPublic, err := eng.DeriveClientPublic(command.ServerPublic)
		if err != nil {
			return writeError(writer, err, proto.CodeInternal, command.RequestID)
		}
		return writeResponse(
			writer,
			proto.ClientKeyDerived(command.ServerPublic, clientPublic),
			command.RequestID,
		)
	case "expose":
		exposure, err := eng.Expose(ctx, engine.Exposure{
			Port: command.Port, Target: command.Target,
			ProxyProtocol: command.ProxyProtocol, Admission: command.Admission,
			Keys: command.Keys, KeyExpiresAtMs: command.KeyExpiresAtMs,
		})
		if err != nil {
			return writeError(writer, err, proto.CodeInternal, command.RequestID)
		}
		var keyCount *int
		if exposure.Admission == proto.AdmissionKeys {
			count := len(exposure.Keys)
			keyCount = &count
		}
		return writeResponse(writer, proto.Exposed(exposure.Port, exposure.Target, exposure.ProxyProtocol, exposure.Admission, keyCount), command.RequestID)
	case "unexpose":
		if err := eng.Unexpose(command.Port); err != nil {
			return writeError(writer, err, proto.CodeInternal, command.RequestID)
		}
		return writeResponse(writer, proto.Unexposed(command.Port), command.RequestID)
	case "mobile-expose":
		exposure, err := eng.MobileExpose(ctx, command.Port, command.Target)
		if err != nil {
			return writeError(writer, err, proto.CodeInternal, command.RequestID)
		}
		return writeResponse(writer, proto.MobileExposed(exposure.Port, exposure.Target), command.RequestID)
	case "mobile-unexpose":
		if err := eng.MobileUnexpose(command.Port); err != nil {
			return writeError(writer, err, proto.CodeInternal, command.RequestID)
		}
		return writeResponse(writer, proto.MobileUnexposed(command.Port), command.RequestID)
	case "mailbox-seal":
		authPub, ciphertext, err := eng.MailboxSeal(command.MailboxSeal.Binding, command.MailboxSeal.Payload)
		if err != nil {
			return writeResponse(writer, proto.Error(codeFor(err, proto.CodeInternal), "Mailbox seal failed."), command.RequestID)
		}
		return writeResponse(writer, proto.MailboxSealed(authPub, ciphertext), command.RequestID)
	case "mailbox-open":
		payload, expiresAtMs, err := eng.MailboxOpen(command.MailboxOpen.AuthorityServerPublic, command.MailboxOpen.Binding, command.MailboxOpen.Ciphertext)
		if err != nil {
			return writeResponse(writer, proto.Error(codeFor(err, proto.CodeInternal), "Mailbox open failed."), command.RequestID)
		}
		return writeResponse(writer, proto.MailboxOpened(expiresAtMs, payload), command.RequestID)
	case "peer-key":
		found, public, err := eng.PeerKey(command.Addr)
		if err != nil {
			return writeError(writer, err, proto.CodeInternal, command.RequestID)
		}
		return writeResponse(writer, proto.PeerKey(command.Addr, found, public), command.RequestID)
	default:
		return writer.Write(proto.Error(proto.CodeBadRequest, "unknown op"))
	}
}

func upConfig(up *proto.UpRequest) engine.UpConfig {
	cfg := engine.UpConfig{
		KeyFile:         up.KeyFile,
		MembershipStore: up.MembershipStore,
		Owner:           up.Owner,
		DeviceID:        up.DeviceID,
		ControlPort:     up.ControlPort,
		InboundTarget:   up.InboundTarget,
		PeerPort:        up.PeerPort,
		AddressFile:     up.AddressFile,
		DERPMapURL:      up.DERPMapURL,
		DERPMapCacheDir: up.DERPMapCacheDir,
		Slots:           up.Slots,
		SlotHold:        time.Duration(up.SlotHoldMs) * time.Millisecond,
		SignedRoster:    up.SignedRoster,
	}
	if up.DERP != nil {
		cfg.DERP = &engine.DERPOverride{
			Host:             up.DERP.Host,
			DERPPort:         up.DERP.DERPPort,
			STUNPort:         up.DERP.STUNPort,
			InsecureForTests: up.DERP.InsecureForTests,
		}
	}
	return cfg
}

func toConnectionTelemetry(source engine.ConnectionTelemetry) proto.ConnectionTelemetry {
	slots := make([]proto.SlotConnectionTelemetry, 0, len(source.Slots))
	for _, slot := range source.Slots {
		recent := make([]proto.ConnectionClose, 0, len(slot.Recent))
		for _, close := range slot.Recent {
			recent = append(recent, proto.ConnectionClose{
				Peer: close.Peer, Slot: close.Slot, MapPort: close.MapPort,
				BytesIn: close.BytesIn, BytesOut: close.BytesOut,
				DurationMs: close.DurationMs, CloseSide: close.CloseSide,
				Errors: proto.CopyErrors{In: close.ErrorIn, Out: close.ErrorOut},
			})
		}
		slots = append(slots, proto.SlotConnectionTelemetry{
			Peer: slot.Peer, Slot: slot.Slot, MapPort: slot.MapPort,
			DialAttempts: slot.DialAttempts, DialFailures: slot.DialFailures,
			DialFailureReasons: slot.DialFailureReasons,
			SplicesEstablished: slot.SplicesEstablished,
			DialFailureCount:   slot.DialFailureCount, LastDialAtMs: slot.LastDialAtMs,
			LastDialError: slot.LastDialError, ClosedCount: slot.ClosedCount,
			CloseReasons: slot.CloseReasons, ErrorCounts: slot.ErrorCounts, Recent: recent,
		})
	}
	return proto.ConnectionTelemetry{RingCapacity: source.RingCapacity, Slots: slots}
}

func toPeerMappings(mappings []engine.Mapping) []proto.PeerMapping {
	peers := make([]proto.PeerMapping, 0, len(mappings))
	for _, mapping := range mappings {
		peers = append(peers, proto.PeerMapping{
			Peer: mapping.Peer, Slot: mapping.Slot,
		})
	}
	return peers
}

// codeFor maps engine sentinel errors to protocol error codes; fallback
// applies to uncoded runtime failures (START_FAILED for up, INTERNAL for
// the other ops).
func codeFor(err error, fallback string) string {
	var coded *membership.Error
	if errors.As(err, &coded) {
		return coded.Value
	}
	switch {
	case errors.Is(err, engine.ErrBadInput):
		return proto.CodeBadRequest
	case errors.Is(err, engine.ErrNotUp):
		return proto.CodeNotUp
	case errors.Is(err, engine.ErrRelayMapUnreachable):
		return proto.CodeRelayMapUnreachable
	case errors.Is(err, engine.ErrRelayMapUntrusted):
		return proto.CodeRelayMapUntrusted
	case errors.Is(err, engine.ErrAlreadyUp):
		return proto.CodeAlreadyUp
	case errors.Is(err, engine.ErrPeerUnknown):
		return proto.CodePeerUnknown
	case errors.Is(err, engine.ErrPortInUse):
		return proto.CodePortInUse
	case errors.Is(err, keys.ErrInvalid):
		return proto.CodeKeyFileInvalid
	case errors.Is(err, engine.ErrMailboxBoxInvalid):
		return proto.CodeMailboxBoxInvalid
	case errors.Is(err, engine.ErrMailboxBoxExpired):
		return proto.CodeMailboxBoxExpired
	default:
		return fallback
	}
}

// secretPattern matches the long base64-ish tokens that library error
// strings may embed (keys, addresses); such text never reaches an event.
var secretPattern = regexp.MustCompile(`[A-Za-z0-9+/_=-]{40,}`)

func writeError(writer *proto.Writer, err error, fallback, requestID string) error {
	message := secretPattern.ReplaceAllString(err.Error(), "[redacted]")
	runes := []rune(message)
	if len(runes) > 256 {
		runes = runes[:256]
	}
	event := proto.Error(codeFor(err, fallback), string(runes))
	event.RelayMapHost = engine.RelayMapHost(err)
	return writeResponse(writer, event, requestID)
}

func writeResponse(writer *proto.Writer, event proto.Event, requestID string) error {
	event.RequestID = requestID
	return writer.Write(event)
}

func membershipResult(event proto.Event, err error) proto.Event {
	if err != nil {
		event.Event = "error"
		event.Data, event.Message = membership.Diagnostic(err)
		event.Code = codeFor(err, proto.CodeInternal)
	}
	return event
}

func boundedOrgResult(event proto.Event) proto.Event {
	encoded, err := json.Marshal(event)
	if err != nil || len(encoded)+1 > membership.MaxFrame {
		event.Event, event.Data = "error", nil
		event.Code, event.Message = "MEMBERSHIP_LIMIT_EXCEEDED", "Roster result too large."
	}
	return event
}

func scanLines(input io.Reader, lines chan<- []byte, scanErr chan<- error, consume func([]byte) bool) {
	reader := bufio.NewReaderSize(struct{ io.Reader }{input}, maxRequestLine)
	for {
		line, err := reader.ReadSlice('\n')
		if len(line) == maxRequestLine && err != nil {
			if !proto.OrgReadPrefix(line) {
				scanErr <- bufio.ErrBufferFull
				return
			}
			for err == bufio.ErrBufferFull {
				_, err = reader.ReadSlice('\n')
			}
			lines <- nil
		} else if len(line) != 0 {
			if err == nil {
				line = line[:len(line)-1]
			}
			if len(line) > 0 && line[len(line)-1] == '\r' {
				line = line[:len(line)-1]
			}
			if len(line) != 0 && !consume(line) {
				lines <- append([]byte(nil), line...)
			}
		}
		if err != nil {
			if err == io.EOF {
				err = nil
			}
			scanErr <- err
			return
		}
	}
}

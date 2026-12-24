// Closed local stdio requests for invitation and direct message sealing and opening.
package proto

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	jsonv2 "encoding/json/v2"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
)

const (
	CodeMailboxBoxInvalid = "MAILBOX_BOX_INVALID"
	CodeMailboxBoxExpired = "MAILBOX_BOX_EXPIRED"
)

type MailboxSealCommand struct {
	Binding keys.MailboxSealBinding
	Payload string
}

type MailboxOpenCommand struct {
	AuthorityServerPublic string
	Binding               keys.MailboxOpenBinding
	Ciphertext            string
}

type DMCommand struct {
	Context keys.DMContext
	Message keys.DMMessage
	Box     keys.DMBox
}

type dmMessageWire struct {
	Binding keys.DMBinding `json:"binding"`
	Payload *string        `json:"payload"`
}

func (w dmMessageWire) message() keys.DMMessage {
	return keys.DMMessage{Binding: w.Binding, Payload: *w.Payload}
}

func parseDM(op string, raw map[string]json.RawMessage) (Command, error) {
	requestID, err := optionalRequestID(raw)
	if err != nil || requestID == "" || requireExactKeys(raw, "v", "op", "requestId", "params") != nil {
		return Command{}, ProtocolError("invalid DM request")
	}
	var cmd DMCommand
	if op == "dm-seal" {
		var p struct {
			keys.DMContext
			dmMessageWire
		}
		if jsonv2.Unmarshal(raw["params"], &p, jsonv2.RejectUnknownMembers(true)) != nil || !p.DMContext.Valid() || p.Payload == nil || !p.message().Valid(p.Purpose) {
			return Command{}, ProtocolError("invalid DM seal fields")
		}
		cmd.Context, cmd.Message = p.DMContext, p.message()
	} else {
		var p struct {
			keys.DMContext
			keys.DMBox
		}
		if jsonv2.Unmarshal(raw["params"], &p, jsonv2.RejectUnknownMembers(true)) != nil || !p.DMContext.Valid() || !p.DMBox.Valid() {
			return Command{}, ProtocolError("invalid DM open fields")
		}
		cmd.Context, cmd.Box = p.DMContext, p.DMBox
	}
	return Command{Op: op, RequestID: requestID, DM: &cmd}, nil
}

func OrgReadPrefix(prefix []byte) bool {
	d := json.NewDecoder(bytes.NewReader(prefix))
	if token, err := d.Token(); err != nil || token != json.Delim('{') {
		return false
	}
	for d.More() {
		key, err := d.Token()
		if err != nil {
			return false
		}
		if key == "op" {
			var op string
			if d.Decode(&op) != nil {
				return false
			}
			switch op {
			case "org-roster-evidence", "org-roster-seal", "org-roster-open":
				return true
			}
			return false
		}
		var value json.RawMessage
		if d.Decode(&value) != nil {
			return false
		}
	}
	return false
}

func parseOrgRead(cmd Command, line []byte, raw map[string]json.RawMessage) (Command, error) {
	if len(line)+1 > membership.MaxFrame {
		return Command{}, ProtocolError("oversized roster line")
	}
	op := cmd.Op
	id, err := optionalRequestID(raw)
	bad := ProtocolError("invalid local roster command")
	if err != nil || id == "" || requireExactKeys(raw, "v", "op", "requestId", "params") != nil {
		return Command{}, bad
	}
	var c membership.OrgRead
	strict := jsonv2.RejectUnknownMembers(true)
	if op == "org-roster-evidence" {
		if jsonv2.Unmarshal(raw["params"], &c.Scope, strict) != nil || !membership.ID(c.Scope.TailnetID, 1024) || !membership.ID(c.Scope.SpaceID, 1024) {
			return Command{}, bad
		}
	} else {
		c.Opening = op == "org-roster-open"
		field := "plaintext"
		if c.Opening {
			field = "box"
		}
		var fields map[string]json.RawMessage
		if json.Unmarshal(raw["params"], &fields) != nil || requireExactKeys(fields, "purpose", "header", field) != nil ||
			jsonv2.Unmarshal(fields["header"], &c.Header, strict) != nil || json.Unmarshal(fields["purpose"], &c.Purpose) != nil ||
			!c.Header.Valid(c.Purpose, time.Now().UnixMilli()) || json.Unmarshal(fields[field], &c.Value) != nil || !keys.ValidRosterPayload(c.Purpose, c.Value, c.Opening) {
			return Command{}, bad
		}
	}
	cmd.RequestID, cmd.OrgRead = id, &c
	return cmd, nil
}

func (cmd Command) OrgReadResult(data json.RawMessage) Event {
	event := Event{V: Version, Event: "membership-result", RequestID: cmd.RequestID, Data: data}
	switch cmd.Op {
	case "org-roster-evidence":
		event.Op = "org-roster-evidence"
	case "org-roster-seal":
		event.Op = "org-roster-seal"
	case "org-roster-open":
		event.Op = "org-roster-open"
	default:
		return Error("BAD_REQUEST", "Invalid roster operation.")
	}
	return event
}

func validMembershipResult(op string, data json.RawMessage) bool {
	switch op {
	case "org-roster-evidence":
		var e membership.OrgEvidence
		return membership.DecodeFields(data, &e) == nil && e.Valid()
	case "org-roster-seal", "org-roster-open":
		var fields map[string]string
		box := op == "org-roster-seal"
		field := "plaintext"
		if box {
			field = "box"
		}
		return jsonv2.Unmarshal(data, &fields) == nil && len(fields) == 1 && keys.ValidRosterPayload("reply", fields[field], box)
	case "dm-seal":
		var box keys.DMBox
		return jsonv2.Unmarshal(data, &box, jsonv2.RejectUnknownMembers(true)) == nil && box.Valid()
	case "dm-open":
		var w dmMessageWire
		if jsonv2.Unmarshal(data, &w, jsonv2.RejectUnknownMembers(true)) != nil || w.Payload == nil {
			return false
		}
		purpose := "body"
		if *w.Payload == "" {
			purpose = "receipt"
		} else if w.Binding.SenderUID == w.Binding.RecipientUID {
			purpose = keys.DeviceMove
		}
		return w.message().Valid(purpose)
	default:
		return membership.ValidateResult(op, data) == nil
	}
}

func MailboxSealed(authorityServerPublic, ciphertext string) Event {
	return Event{
		V:                     Version,
		Event:                 "mailbox-sealed",
		AuthorityServerPublic: authorityServerPublic,
		Ciphertext:            ciphertext,
	}
}

func MailboxOpened(expiresAtMs int64, payload string) Event {
	exp := expiresAtMs
	return Event{
		V:           Version,
		Event:       "mailbox-opened",
		ExpiresAtMs: &exp,
		Payload:     payload,
	}
}

func validBase64URLUnpadded(s string, maxLen int) bool {
	if s == "" || len(s) > maxLen || strings.ContainsRune(s, '=') {
		return false
	}
	_, err := base64.RawURLEncoding.DecodeString(s)
	return err == nil
}

func parseJSONPositiveInt64(raw json.RawMessage) (int64, bool) {
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" || trimmed[0] == '-' {
		return 0, false
	}
	val, err := strconv.ParseInt(trimmed, 10, 64)
	if err != nil || val <= 0 || val > membership.MaxNumber {
		return 0, false
	}
	return val, true
}

func parseMailboxSeal(line []byte, raw map[string]json.RawMessage) (Command, error) {
	if err := requireExactKeys(raw, "v", "op", "requestId", "binding", "payload"); err != nil {
		return Command{}, err
	}
	var bindRaw map[string]json.RawMessage
	if err := decodeExact(raw["binding"], &bindRaw); err != nil {
		return Command{}, ProtocolError("mailbox-seal binding must be an object")
	}
	if err := requireExactKeys(bindRaw, "requestId", "mailboxId", "org", "uid", "owner", "devicePublicKey", "expiresAtMs"); err != nil {
		return Command{}, err
	}
	if _, ok := parseJSONPositiveInt64(bindRaw["expiresAtMs"]); !ok {
		return Command{}, ProtocolError("expiresAtMs must be a positive integer")
	}
	var wire struct {
		V         int                     `json:"v"`
		Op        string                  `json:"op"`
		RequestID string                  `json:"requestId"`
		Binding   keys.MailboxSealBinding `json:"binding"`
		Payload   string                  `json:"payload"`
	}
	if err := decodeExact(line, &wire); err != nil {
		return Command{}, ProtocolError("invalid mailbox-seal fields")
	}
	if wire.RequestID == "" || len(wire.RequestID) > MaxRequestIDLength {
		return Command{}, ProtocolError("requestId must be a non-empty string")
	}
	if !membership.ID(wire.Binding.RequestID, 128) || !membership.ID(wire.Binding.MailboxID, 128) ||
		!membership.ID(wire.Binding.Org, 1024) || !keys.ValidBareUID(wire.Binding.UID) ||
		!keys.ValidOpaqueOwner(wire.Binding.Owner) || !nodePublic.MatchString(wire.Binding.DevicePublicKey) {
		return Command{}, ProtocolError("invalid mailbox-seal binding")
	}
	if len(wire.Payload) == 0 || len(wire.Payload) > keys.MaxMailboxPayload || !utf8.ValidString(wire.Payload) {
		return Command{}, ProtocolError("invalid mailbox-seal payload")
	}
	return Command{
		Op:        "mailbox-seal",
		RequestID: wire.RequestID,
		MailboxSeal: &MailboxSealCommand{
			Binding: wire.Binding,
			Payload: wire.Payload,
		},
	}, nil
}

func parseMailboxOpen(line []byte, raw map[string]json.RawMessage) (Command, error) {
	if err := requireExactKeys(raw, "v", "op", "requestId", "authorityServerPublic", "binding", "ciphertext"); err != nil {
		return Command{}, err
	}
	var bindRaw map[string]json.RawMessage
	if err := decodeExact(raw["binding"], &bindRaw); err != nil {
		return Command{}, ProtocolError("mailbox-open binding must be an object")
	}
	if err := requireExactKeys(bindRaw, "requestId", "mailboxId", "org", "uid"); err != nil {
		return Command{}, err
	}
	var wire struct {
		V                     int                     `json:"v"`
		Op                    string                  `json:"op"`
		RequestID             string                  `json:"requestId"`
		AuthorityServerPublic string                  `json:"authorityServerPublic"`
		Binding               keys.MailboxOpenBinding `json:"binding"`
		Ciphertext            string                  `json:"ciphertext"`
	}
	if err := decodeExact(line, &wire); err != nil {
		return Command{}, ProtocolError("invalid mailbox-open fields")
	}
	if wire.RequestID == "" || len(wire.RequestID) > MaxRequestIDLength {
		return Command{}, ProtocolError("requestId must be a non-empty string")
	}
	if !nodePublic.MatchString(wire.AuthorityServerPublic) ||
		!membership.ID(wire.Binding.RequestID, 128) || !membership.ID(wire.Binding.MailboxID, 128) ||
		!membership.ID(wire.Binding.Org, 1024) || !keys.ValidBareUID(wire.Binding.UID) {
		return Command{}, ProtocolError("invalid mailbox-open binding")
	}
	if !validBase64URLUnpadded(wire.Ciphertext, keys.MaxMailboxCiphertext) {
		return Command{}, ProtocolError("invalid mailbox-open ciphertext")
	}
	return Command{
		Op:        "mailbox-open",
		RequestID: wire.RequestID,
		MailboxOpen: &MailboxOpenCommand{
			AuthorityServerPublic: wire.AuthorityServerPublic,
			Binding:               wire.Binding,
			Ciphertext:            wire.Ciphertext,
		},
	}, nil
}

func validateMailboxEvent(raw map[string]json.RawMessage, event Event) error {
	if event.RequestID == "" || len(event.RequestID) > MaxRequestIDLength {
		return ProtocolError("mailbox event requestId is invalid")
	}
	switch event.Event {
	case "mailbox-sealed":
		if err := requireExactKeys(raw, "v", "event", "requestId", "authorityServerPublic", "ciphertext"); err != nil {
			return err
		}
		if !nodePublic.MatchString(event.AuthorityServerPublic) || !validBase64URLUnpadded(event.Ciphertext, keys.MaxMailboxCiphertext) {
			return ProtocolError("invalid mailbox-sealed event")
		}
	case "mailbox-opened":
		if err := requireExactKeys(raw, "v", "event", "requestId", "expiresAtMs", "payload"); err != nil {
			return err
		}
		if bytes.Equal(bytes.TrimSpace(raw["expiresAtMs"]), []byte("null")) || event.ExpiresAtMs == nil {
			return ProtocolError("invalid mailbox-opened expiresAtMs")
		}
		if _, ok := parseJSONPositiveInt64(raw["expiresAtMs"]); !ok {
			return ProtocolError("invalid mailbox-opened expiresAtMs")
		}
		if len(event.Payload) == 0 || len(event.Payload) > keys.MaxMailboxPayload || !utf8.ValidString(event.Payload) {
			return ProtocolError("invalid mailbox-opened payload")
		}
	}
	return nil
}

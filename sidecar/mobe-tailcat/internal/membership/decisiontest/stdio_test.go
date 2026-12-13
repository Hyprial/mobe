package decisiontest

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
)

func localFrame(version int, op, params string) []byte {
	return fmt.Appendf(nil, `{"v":%d,"op":%q,"requestId":"req","params":%s}`, version, op, params)
}

func TestV7WithdrawIsLocalAndDecisionPagingRemainsStaged(t *testing.T) {
	if membership.DecisionProtocolVersion != 8 || proto.Version != 7 || membership.PeerVersion != 2 {
		t.Fatal("unexpected stdio or peer version")
	}
	for op, params := range map[string]string{
		"invite-decisions": `{"tailnetId":"root","after":"a"}`,
		"invite-withdraw":  `{"tailnetId":"root","inviteId":"a","generation":"g","operationId":"w"}`,
	} {
		frame := localFrame(8, op, params)
		r, err := membership.ParseDecisionCommand(frame)
		if err != nil || r.V != 8 || r.RequestID != "req" || r.Op != op || string(r.Params) != params {
			t.Fatalf("%s: lost command fields or correlation: %v", op, err)
		}
		if membership.IsOp(op) != (op == "invite-withdraw") {
			t.Fatalf("unexpected registration for %s on v7", op)
		}
		for _, v := range []int{7, 8} {
			if _, err := proto.ParseCommand(localFrame(v, op, params)); (err == nil) != (v == 7 && op == "invite-withdraw") {
				t.Fatalf("unexpected serving verdict for v%d %s", v, op)
			}
		}
		for _, v := range []int{2, 7, 9} {
			_, err := membership.ParseDecisionCommand(localFrame(v, op, params))
			requireCode(t, err, "SIDECAR_PROTOCOL_MISMATCH")
		}
	}
}

func TestDecisionCommandFields(t *testing.T) {
	const create = `"operationId":"c","tailnetId":"root","spaceId":"child","expiresAtMs":100`
	const withdraw = `"operationId":"w","tailnetId":"root","inviteId":"i","generation":"g"`
	const binding = `,"boundOwner":"u","boundSubject":"uid","boundClientPublic":"`
	for _, tc := range []struct {
		op, fields string
		valid      bool
	}{
		{"invite-decisions", `"tailnetId":"root"`, true},
		{"invite-decisions", `"tailnetId":"root","after":"` + strings.Repeat("a", 128) + `"`, true},
		{"invite-decisions", `"tailnetId":"root","after":"` + strings.Repeat("a", 129) + `"`, false},
		{"invite-decisions", `"tailnetId":"root","after":""`, false},
		{"invite-decisions", `"tailnetId":"root","after":null`, false},
		{"invite-decisions", `"tailnetId":"root","after":"a","after":"b"`, false},
		{"invite-decisions", `"tailnetId":"root","After":"a"`, false},
		{"invite-decisions", `"tailnetId":"root","token":"unexpected"`, false},
		{"invite-decisions", `"tailnetId":""`, false},
		{"invite-decisions", `"after":"i"`, false},
		{"invite-withdraw", strings.Replace(withdraw, `"g"`, `""`, 1), false},
		{"invite-withdraw", strings.Replace(withdraw, `"i"`, `""`, 1), false},
		{"invite-withdraw", strings.Replace(withdraw, `"w"`, `""`, 1), false},
		{"invite-withdraw", strings.Replace(withdraw, `,"generation":"g"`, "", 1), false},
		{"invite-withdraw", withdraw + `,"generation":"other"`, false},
		{"invite-create", create, true},
		{"invite-create", create + binding + newNodeKey() + `"`, true},
		{"invite-create", create + `,"boundSubject":""`, false},
		{"invite-create", create + `,"boundOwner":"","boundSubject":"","boundClientPublic":""`, false},
		{"invite-create", create + `,"BoundOwner":"u"`, false},
		{"org-member-admitted", `"code":""`, false},
		{"membership-status", `"tailnetId":"root"`, true},
	} {
		frame := localFrame(8, tc.op, "{"+tc.fields+"}")
		_, err := membership.ParseDecisionCommand(frame)
		if (err == nil) != tc.valid {
			t.Errorf("%s %s: valid=%t, err=%v", tc.op, tc.fields, tc.valid, err)
		}
	}
	for _, raw := range []string{
		`{"v":8,"op":"invite-decisions","requestId":"r","params":{"tailnetId":"t"},"sender":null}`,
		`{"v":8,"op":"invite-decisions","requestId":"r","params":{"tailnetId":"t"},"Op":"membership-status"}`,
	} {
		if _, err := membership.ParseDecisionCommand([]byte(raw)); err == nil {
			t.Error("accepted a noncanonical stdio envelope")
		}
	}
}

func TestDecisionResultWire(t *testing.T) {
	row := membership.InviteDecision{TailnetID: "tn", SpaceID: "s", InviteID: "i", Generation: "g", State: "expired"}
	page := membership.InviteDecisionsResult{Decisions: []membership.InviteDecision{row}, Next: "i"}
	withdraw := membership.WithdrawResult{TailnetID: "tn", SpaceID: "s", InviteID: "i", Generation: "g", State: "withdrawn", Withdrawn: true}
	for op, result := range map[string]any{"invite-decisions": page, "invite-withdraw": withdraw} {
		data, err := json.Marshal(result)
		if err != nil || membership.ValidateDecisionResult(op, data) != nil {
			t.Fatalf("valid %s result refused", op)
		}
		if (membership.ValidateResult(op, data) == nil) != (op == "invite-withdraw") {
			t.Fatalf("unexpected v7 verdict for %s result", op)
		}
		for _, v := range []int{7, 8} {
			frame := fmt.Appendf(nil, `{"v":%d,"event":"membership-result","requestId":"r","op":%q,"data":%s}`, v, op, data)
			if _, err := proto.ParseEvent(frame); (err == nil) != (v == 7 && op == "invite-withdraw") {
				t.Fatalf("unexpected serving verdict for v%d %s result", v, op)
			}
		}
		for _, bad := range []string{
			strings.Replace(string(data), `"deviceId":""`, `"deviceId":"d"`, 1),
			strings.Replace(string(data), `"generation":"g",`, "", 1),
			strings.Replace(string(data), `"state":`, `"State":"issued","state":`, 1),
			strings.Replace(string(data), `"owner":""`, `"owner":null`, 1),
			strings.Replace(string(data), `"spaceId":`, `"extra":1,"spaceId":`, 1),
		} {
			if bad == string(data) || membership.ValidateDecisionResult(op, []byte(bad)) == nil {
				t.Errorf("%s accepted malformed result: %s", op, bad)
			}
		}
	}
	for _, bad := range []string{`{"decisions":[],"next":"i"}`, `{"decisions":null,"next":""}`, `{"decisions":[]}`} {
		if membership.ValidateDecisionResult("invite-decisions", []byte(bad)) == nil {
			t.Error("accepted invalid page")
		}
	}
}

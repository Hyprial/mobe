package decisiontest

import (
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"tailscale.com/types/key"
)

const testNowMs int64 = 1_700_000_000_000

func newNodeKey() string { return key.NewNode().Public().String() }

func consumedKeys() (string, string, string) { return newNodeKey(), newNodeKey(), newNodeKey() }

func requireCode(t *testing.T, err error, want string) {
	t.Helper()
	if err == nil {
		t.Fatalf("got nil error, want %s", want)
	}
	if got := membership.Code(err); got != want {
		t.Fatalf("got code %q (%v), want %q", got, err, want)
	}
}

func makeRecord(id, gen, space, state string) membership.InvitationRecord {
	return membership.InvitationRecord{
		Invite:     membership.Invite{InviteID: id, Token: "tok-" + id, SpaceID: space, ExpiresAtMs: testNowMs + 60_000, State: state},
		Generation: gen,
	}
}

func withBound(r membership.InvitationRecord, owner, subject, clientPub string) membership.InvitationRecord {
	r.BoundOwner, r.BoundSubject, r.BoundClientPublic = owner, subject, clientPub
	return r
}

func withConsumed(r membership.InvitationRecord, owner, device, peer, master, server string) membership.InvitationRecord {
	r.Owner, r.DeviceID, r.Peer, r.MasterPublic, r.ServerPublic = owner, device, peer, master, server
	return r
}

func makeV3(id, token string, exp int64) membership.InviteV3 {
	return membership.InviteV3{Version: 3, TailnetID: "tn-1", InviteID: id, Token: token, ExpiresAtMs: exp}
}

func mustDecisions(t *testing.T, rows membership.InvitationRecords, tailnetID, after string) (json.RawMessage, membership.InviteDecisionsResult) {
	t.Helper()
	raw, err := rows.Decisions(tailnetID, after, testNowMs)
	if err != nil {
		t.Fatalf("Decisions(%q, %q) failed: %v", tailnetID, after, err)
	}
	if len(raw) > membership.MaxFrame-1024 {
		t.Fatalf("page size %d exceeds MaxFrame-1024 (%d)", len(raw), membership.MaxFrame-1024)
	}
	var out membership.InviteDecisionsResult
	if err := membership.Decode(raw, &out); err != nil {
		t.Fatalf("decode decisions failed: %v", err)
	}
	if out.Decisions == nil {
		t.Fatalf("decisions is nil, want empty array")
	}
	return raw, out
}

func TestCreateUnrestrictedBoundConflictAndValidation(t *testing.T) {
	boundKey := newNodeKey()
	t.Run("unrestricted and bound", func(t *testing.T) {
		rows := membership.InvitationRecords{}
		openRec, err := rows.Create(membership.CreateParams{
			OperationID: "gen-open-1", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 3_600_000,
		}, testNowMs)
		if err != nil {
			t.Fatalf("unrestricted create failed: %v", err)
		}
		wantOpen := makeRecord(openRec.InviteID, "gen-open-1", "space-root", membership.InviteStateIssued)
		wantOpen.Token, wantOpen.ExpiresAtMs = openRec.Token, testNowMs+3_600_000
		if openRec.InviteID == "" || openRec.Token == "" || openRec.InviteID == openRec.Token || openRec != wantOpen || rows[openRec.InviteID] != openRec {
			t.Fatal("unexpected unrestricted record or stored copy")
		}
		boundRec, err := rows.Create(membership.CreateParams{
			OperationID: "gen-bound-1", TailnetID: "tn-1", SpaceID: "space-child", ExpiresAtMs: testNowMs + 60_000,
			BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: boundKey,
		}, testNowMs)
		if err != nil {
			t.Fatalf("bound create failed: %v", err)
		}
		wantBound := withBound(makeRecord(boundRec.InviteID, "gen-bound-1", "space-child", membership.InviteStateIssued), "bob", "sub-bob-1", boundKey)
		wantBound.Token = boundRec.Token
		if boundRec.InviteID == "" || boundRec.Token == "" || boundRec.InviteID == openRec.InviteID ||
			boundRec.Token == openRec.Token || boundRec != wantBound || rows[boundRec.InviteID] != boundRec {
			t.Fatal("unexpected bound record or stored copy")
		}
	})

	peer, master, server := consumedKeys()
	rows := membership.InvitationRecords{
		"inv-issued":    makeRecord("inv-issued", "gen-issued", "space-root", membership.InviteStateIssued),
		"inv-redeemed":  withConsumed(makeRecord("inv-redeemed", "gen-redeemed", "space-root", membership.InviteStateRedeemed), "carol", "dev-carol", peer, master, server),
		"inv-withdrawn": makeRecord("inv-withdrawn", "gen-withdrawn", "space-root", membership.InviteStateWithdrawn),
	}
	snapshot := maps.Clone(rows)

	for _, tc := range []struct{ name, gen, want string }{
		{"issued conflict", "gen-issued", "OPERATION_CONFLICT"},
		{"redeemed conflict", "gen-redeemed", "OPERATION_CONFLICT"},
		{"withdrawn conflict", "gen-withdrawn", "INVITE_WITHDRAWN"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, err := rows.Create(membership.CreateParams{OperationID: tc.gen, TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 60_000}, testNowMs)
			requireCode(t, err, tc.want)
			if !maps.Equal(rows, snapshot) {
				t.Fatalf("conflict mutated rows")
			}
		})
	}
	for _, tc := range []struct {
		name   string
		params membership.CreateParams
	}{
		{"empty operationId", membership.CreateParams{TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 60_000}},
		{"empty spaceId", membership.CreateParams{OperationID: "gen-bad-1", TailnetID: "tn-1", ExpiresAtMs: testNowMs + 60_000}},
		{"expiry equals now", membership.CreateParams{OperationID: "gen-bad-2", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs}},
		{"expiry past", membership.CreateParams{OperationID: "gen-bad-3", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs - 1}},
		{"expiry over window", membership.CreateParams{OperationID: "gen-bad-4", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 3_600_001}},
		{"only boundOwner", membership.CreateParams{OperationID: "gen-bad-5", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 60_000, BoundOwner: "bob"}},
		{"missing boundSubject", membership.CreateParams{OperationID: "gen-bad-6", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 60_000, BoundOwner: "bob", BoundClientPublic: boundKey}},
		{"missing boundClientPublic", membership.CreateParams{OperationID: "gen-bad-7", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 60_000, BoundOwner: "bob", BoundSubject: "sub-bob-1"}},
		{"user prefixed boundSubject", membership.CreateParams{OperationID: "gen-bad-8", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 60_000, BoundOwner: "bob", BoundSubject: "user:sub-bob-1", BoundClientPublic: boundKey}},
		{"invalid boundClientPublic", membership.CreateParams{OperationID: "gen-bad-9", TailnetID: "tn-1", SpaceID: "space-root", ExpiresAtMs: testNowMs + 60_000, BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: "not-a-node-key"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, err := rows.Create(tc.params, testNowMs)
			requireCode(t, err, "BAD_REQUEST")
			if !maps.Equal(rows, snapshot) {
				t.Fatalf("invalid create mutated rows")
			}
		})
	}
}

func TestCheckCreateReplay(t *testing.T) {
	peer, master, server := consumedKeys()
	rows := membership.InvitationRecords{
		"inv-issued":    makeRecord("inv-issued", "gen-issued", "space-1", membership.InviteStateIssued),
		"inv-redeemed":  withConsumed(makeRecord("inv-redeemed", "gen-redeemed", "space-1", membership.InviteStateRedeemed), "alice", "dev-alice", peer, master, server),
		"inv-withdrawn": makeRecord("inv-withdrawn", "gen-withdrawn", "space-1", membership.InviteStateWithdrawn),
	}
	issuedV3 := makeV3("inv-issued", "tok-inv-issued", testNowMs+60_000)
	if err := rows.CheckCreateReplay("gen-issued", issuedV3); err != nil {
		t.Fatalf("valid issued replay failed: %v", err)
	}
	if err := rows.CheckCreateReplay("gen-redeemed", makeV3("inv-redeemed", "tok-inv-redeemed", testNowMs+60_000)); err != nil {
		t.Fatalf("valid redeemed replay failed: %v", err)
	}

	for _, tc := range []struct {
		name   string
		gen    string
		invite membership.InviteV3
		want   string
	}{
		{"stale after withdrawal", "gen-withdrawn", makeV3("inv-withdrawn", "tok-inv-withdrawn", testNowMs+60_000), "INVITE_WITHDRAWN"},
		{"missing row", "gen-missing", makeV3("inv-missing", "tok-missing", testNowMs+60_000), "INVITE_WITHDRAWN"},
		{"generation mismatch", "gen-other", issuedV3, "INVITE_WITHDRAWN"},
		{"token mismatch", "gen-issued", makeV3("inv-issued", "tok-wrong", testNowMs+60_000), "MEMBERSHIP_STORE_INVALID"},
		{"expiry mismatch", "gen-issued", makeV3("inv-issued", "tok-inv-issued", testNowMs+60_001), "MEMBERSHIP_STORE_INVALID"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			requireCode(t, rows.CheckCreateReplay(tc.gen, tc.invite), tc.want)
		})
	}
}

func TestWithdrawLifecycleAndErrors(t *testing.T) {
	peer, master, server := consumedKeys()
	openOrig := withBound(makeRecord("inv-open", "gen-open", "space-open", membership.InviteStateIssued), "dave", "sub-dave", newNodeKey())
	usedOrig := withConsumed(withBound(makeRecord("inv-used", "gen-used", "space-used", membership.InviteStateRedeemed), "erin", "sub-erin", peer), "erin", "dev-erin", peer, master, server)
	sibling := makeRecord("inv-sibling", "gen-sibling", "space-sibling", membership.InviteStateIssued)
	rows := membership.InvitationRecords{"inv-open": openOrig, "inv-used": usedOrig, "inv-sibling": sibling}

	beforeErr := maps.Clone(rows)
	for _, tc := range []struct{ id, gen, want string }{
		{"inv-missing", "gen-any", "INVITE_INVALID"},
		{"inv-open", "gen-wrong", "INVITE_GENERATION_MISMATCH"},
	} {
		_, err := rows.Withdraw("tn-1", tc.id, tc.gen)
		requireCode(t, err, tc.want)
		if !maps.Equal(rows, beforeErr) {
			t.Fatalf("failed withdraw for %s mutated rows", tc.id)
		}
	}

	wantOpenRow := openOrig
	wantOpenRow.State = membership.InviteStateWithdrawn
	wantOpen := membership.WithdrawResult{
		TailnetID: "tn-1", SpaceID: "space-open", InviteID: "inv-open", Generation: "gen-open",
		State: membership.InviteStateWithdrawn, Withdrawn: true, Consumed: false,
	}
	for attempt := 1; attempt <= 2; attempt++ {
		if got, err := rows.Withdraw("tn-1", "inv-open", "gen-open"); err != nil || got != wantOpen {
			t.Fatalf("open withdraw attempt %d got (%+v, %v), want (%+v, nil)", attempt, got, err, wantOpen)
		}
		if rows["inv-open"] != wantOpenRow || rows["inv-used"] != usedOrig || rows["inv-sibling"] != sibling {
			t.Fatalf("open withdraw attempt %d mutated unexpected row", attempt)
		}
	}
	requireCode(t, rows.CheckCreateReplay("gen-open", makeV3("inv-open", "tok-inv-open", testNowMs+60_000)), "INVITE_WITHDRAWN")

	wantUsedRow := usedOrig
	wantUsedRow.State = membership.InviteStateWithdrawn
	wantUsed := membership.WithdrawResult{
		TailnetID: "tn-1", SpaceID: "space-used", InviteID: "inv-used", Generation: "gen-used",
		State: membership.InviteStateWithdrawn, Withdrawn: true, Consumed: true,
		Owner: "erin", DeviceID: "dev-erin", Peer: peer, MasterPublic: master, ServerPublic: server,
	}
	for attempt := 1; attempt <= 2; attempt++ {
		if got, err := rows.Withdraw("tn-1", "inv-used", "gen-used"); err != nil || got != wantUsed {
			t.Fatalf("consumed withdraw attempt %d got (%+v, %v), want (%+v, nil)", attempt, got, err, wantUsed)
		}
		if rows["inv-used"] != wantUsedRow || rows["inv-open"] != wantOpenRow || rows["inv-sibling"] != sibling {
			t.Fatalf("consumed withdraw attempt %d failed identity preservation", attempt)
		}
	}
}

func TestInvalidRecordRefusedBeforeProjectionOrMutation(t *testing.T) {
	peer, master, server := consumedKeys()
	for name, change := range map[string]func(*membership.InvitationRecord){
		"legacy claim":    func(r *membership.InvitationRecord) { r.State = "claimed" },
		"wrong map key":   func(r *membership.InvitationRecord) { r.InviteID = "other" },
		"stray identity":  func(r *membership.InvitationRecord) { r.DeviceID = "stray" },
		"missing token":   func(r *membership.InvitationRecord) { r.Token = "" },
		"missing expiry":  func(r *membership.InvitationRecord) { r.ExpiresAtMs = 0 },
		"partial binding": func(r *membership.InvitationRecord) { r.BoundOwner = "owner" },
		"different device": func(r *membership.InvitationRecord) {
			r.State = membership.InviteStateRedeemed
			*r = withConsumed(withBound(*r, "owner", "uid", newNodeKey()), "owner", "device", peer, master, server)
		},
	} {
		t.Run(name, func(t *testing.T) {
			r := makeRecord("b", "gen-b", "scope", membership.InviteStateIssued)
			change(&r)
			rows := membership.InvitationRecords{"a": makeRecord("a", "gen-a", "scope", membership.InviteStateIssued), "b": r}
			before := maps.Clone(rows)
			data, err := rows.Decisions("tn-1", "", testNowMs)
			requireCode(t, err, "MEMBERSHIP_STORE_INVALID")
			if len(data) != 0 {
				t.Fatal("returned a partial page")
			}
			requireCode(t, rows.CheckCreateReplay(r.Generation, makeV3("b", r.Token, r.ExpiresAtMs)), "MEMBERSHIP_STORE_INVALID")
			_, err = rows.Withdraw("tn-1", "b", r.Generation)
			requireCode(t, err, "MEMBERSHIP_STORE_INVALID")
			if !maps.Equal(rows, before) {
				t.Fatal("invalid record was modified")
			}
		})
	}
}

func TestDecisionsOrderingCursorsScopesAndRedaction(t *testing.T) {
	if _, emptyOut := mustDecisions(t, membership.InvitationRecords{}, "tn-1", ""); len(emptyOut.Decisions) != 0 || emptyOut.Next != "" {
		t.Fatalf("empty decisions got %+v", emptyOut)
	}

	boundOnlyKey := newNodeKey()
	peerB, masterB, serverB := consumedKeys()
	peerA, masterA, serverA := consumedKeys()
	rows := membership.InvitationRecords{
		"inv-a":  withConsumed(withBound(makeRecord("inv-a", "gen-a", "space-child-2", membership.InviteStateWithdrawn), "frank", "sub-frank", peerA), "frank", "dev-frank", peerA, masterA, serverA),
		"inv-10": withBound(makeRecord("inv-10", "gen-10", "space-root", membership.InviteStateIssued), "grace", "sub-grace", boundOnlyKey),
		"inv-B":  withConsumed(makeRecord("inv-B", "gen-B", "space-child-1", membership.InviteStateRedeemed), "heidi", "dev-heidi", peerB, masterB, serverB),
		"inv-2":  makeRecord("inv-2", "gen-2", "space-root", membership.InviteStateWithdrawn),
	}

	raw, out := mustDecisions(t, rows, "tn-1", "")
	if strings.Contains(string(raw), "tok-inv-") || strings.Contains(string(raw), boundOnlyKey) {
		t.Fatalf("decisions leaked token or boundClientPublic in raw JSON")
	}
	var rawObj struct {
		Decisions []map[string]any `json:"decisions"`
	}
	if err := json.Unmarshal(raw, &rawObj); err != nil {
		t.Fatal(err)
	}
	for i, item := range rawObj.Decisions {
		for _, secret := range []string{"token", "boundClientPublic", "boundOwner", "expiresAtMs"} {
			if _, ok := item[secret]; ok {
				t.Fatalf("decision[%d] leaked %q", i, secret)
			}
		}
	}
	if _, has := rawObj.Decisions[1]["boundSubject"]; has {
		t.Fatalf("unrestricted decision must omit boundSubject")
	}

	want := []membership.InviteDecision{
		{BoundSubject: "sub-grace", InviteID: "inv-10", Generation: "gen-10", TailnetID: "tn-1", SpaceID: "space-root", State: membership.InviteStateIssued},
		{InviteID: "inv-2", Generation: "gen-2", TailnetID: "tn-1", SpaceID: "space-root", State: membership.InviteStateWithdrawn},
		{InviteID: "inv-B", Generation: "gen-B", TailnetID: "tn-1", SpaceID: "space-child-1", State: membership.InviteStateRedeemed, Owner: "heidi", DeviceID: "dev-heidi", Peer: peerB, MasterPublic: masterB, ServerPublic: serverB},
		{BoundSubject: "sub-frank", InviteID: "inv-a", Generation: "gen-a", TailnetID: "tn-1", SpaceID: "space-child-2", State: membership.InviteStateWithdrawn, Owner: "frank", DeviceID: "dev-frank", Peer: peerA, MasterPublic: masterA, ServerPublic: serverA},
	}
	if out.Next != "" || !slices.Equal(out.Decisions, want) {
		t.Fatalf("decisions mismatch: next=%q got=%+v want=%+v", out.Next, out.Decisions, want)
	}
	late, err := rows.Decisions("tn-1", "", rows["inv-10"].ExpiresAtMs)
	if err != nil {
		t.Fatal(err)
	}
	want[0].State = "expired"
	if page := assertDecisionsNoToken(t, late, "tok-inv-", boundOnlyKey); !slices.Equal(page.Decisions, want) || page.Next != "" {
		t.Fatal("only the unconsumed issued decision should change at expiry")
	}
	if _, afterOut := mustDecisions(t, rows, "tn-1", "inv-2"); afterOut.Next != "" || len(afterOut.Decisions) != 2 ||
		afterOut.Decisions[0].InviteID != "inv-B" || afterOut.Decisions[1].InviteID != "inv-a" {
		t.Fatalf("exclusive cursor after inv-2 got %+v", afterOut)
	}
	if _, pastOut := mustDecisions(t, rows, "tn-1", "inv-a"); len(pastOut.Decisions) != 0 || pastOut.Next != "" {
		t.Fatalf("cursor at last id got %+v", pastOut)
	}
}

func TestDecisionsPageBoundary64And65(t *testing.T) {
	rows := membership.InvitationRecords{}
	for i := 0; i < membership.MaxDecisionsPage; i++ {
		id := fmt.Sprintf("inv-%03d", i)
		rows[id] = makeRecord(id, fmt.Sprintf("gen-%03d", i), fmt.Sprintf("space-%d", i%3), membership.InviteStateIssued)
	}
	if _, out64 := mustDecisions(t, rows, "tn-1", ""); len(out64.Decisions) != membership.MaxDecisionsPage || out64.Next != "" ||
		out64.Decisions[0].InviteID != "inv-000" || out64.Decisions[63].InviteID != "inv-063" {
		t.Fatalf("64-row page got len=%d next=%q", len(out64.Decisions), out64.Next)
	}
	rows["inv-064"] = makeRecord("inv-064", "gen-064", "space-extra", membership.InviteStateIssued)
	_, p1 := mustDecisions(t, rows, "tn-1", "")
	if len(p1.Decisions) != membership.MaxDecisionsPage || p1.Next != "inv-063" {
		t.Fatalf("65-row page 1 got len=%d next=%q, want 64 and inv-063", len(p1.Decisions), p1.Next)
	}
	if _, p2 := mustDecisions(t, rows, "tn-1", p1.Next); len(p2.Decisions) != 1 || p2.Decisions[0].InviteID != "inv-064" || p2.Next != "" {
		t.Fatalf("65-row page 2 got %+v, want inv-064 and empty next", p2)
	}
}

func TestDecisionsByteBoundBefore64(t *testing.T) {
	const totalRows = 50
	owner, uid := "owner-"+strings.Repeat("<", 1018), "uid-"+strings.Repeat("<", 1020)
	device, scope := "dev-"+strings.Repeat("<", 1020), "scope-"+strings.Repeat("<", 1018)

	rows := membership.InvitationRecords{}
	all := make([]membership.InviteDecision, 0, totalRows)
	for i := 0; i < totalRows; i++ {
		id, gen := fmt.Sprintf("inv-%03d", i)+strings.Repeat("<", 120), fmt.Sprintf("gen-%03d", i)
		peer, master, server := consumedKeys()
		rows[id] = withConsumed(withBound(makeRecord(id, gen, scope, membership.InviteStateRedeemed), owner, uid, peer), owner, device, peer, master, server)
		all = append(all, membership.InviteDecision{
			BoundSubject: uid, InviteID: id, Generation: gen, TailnetID: "tn-big", SpaceID: scope,
			State: membership.InviteStateRedeemed, Owner: owner, DeviceID: device,
			Peer: peer, MasterPublic: master, ServerPublic: server,
		})
	}
	if unpaged, err := json.Marshal(membership.InviteDecisionsResult{Decisions: all}); err != nil || len(unpaged) <= membership.MaxFrame-1024 {
		t.Fatalf("fixture must exceed byte bound before 64: len=%d err=%v", len(unpaged), err)
	}

	var collected []membership.InviteDecision
	after, pages := "", 0
	for {
		_, page := mustDecisions(t, rows, "tn-big", after)
		pages++
		if pages == 1 && (len(page.Decisions) == 0 || len(page.Decisions) >= totalRows || len(page.Decisions) >= membership.MaxDecisionsPage) {
			t.Fatalf("page 1 must split by byte bound before 64: got len=%d", len(page.Decisions))
		}
		start := len(collected)
		collected = append(collected, page.Decisions...)
		if len(collected) < totalRows {
			n := len(collected) + 1
			larger := membership.InviteDecisionsResult{Decisions: all[start:n]}
			if n < totalRows {
				larger.Next = all[n-1].InviteID
			}
			if data, err := json.Marshal(larger); err != nil || len(data) <= membership.MaxFrame-1024 {
				t.Fatalf("page %d stopped early, next row would fit (%d bytes, %v)", pages, len(data), err)
			}
		}
		if page.Next == "" {
			break
		}
		if page.Next != page.Decisions[len(page.Decisions)-1].InviteID || pages > totalRows {
			t.Fatalf("invalid pagination state on page %d: next=%q", pages, page.Next)
		}
		after = page.Next
	}
	if pages < 2 || !slices.Equal(collected, all) {
		t.Fatalf("got %d rows across %d pages (match=%v), want %d across >=2", len(collected), pages, slices.Equal(collected, all), totalRows)
	}
}

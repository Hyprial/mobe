// Tests for local authority-only invite-withdraw, replay fail-closed on withdrawn,
// consumed-invite withdrawal preserving device info, concurrency ordering, and
// bounded paginated invite-decisions listing.
package decisiontest

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
)

func TestInviteWithdrawLifecycleIdempotencyAndFailClosedReplay(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev")
	bob := newIdentity(t, "bob", "bob-dev")
	authority, storePath, auth := openAuthority(t, alice, "tn-w")
	member := openMember(t, bob, auth, "tn-w")
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	createParams := membership.CreateParams{
		OperationID: "gen-w-1",
		TailnetID:   "tn-w",
		SpaceID:     "sub-space-w",
		ExpiresAtMs: expiry,
	}
	createdRaw, err := authority.Execute(context.Background(), localReq(t, "invite-create", "c1", createParams))
	if err != nil {
		t.Fatalf("invite-create failed: %v", err)
	}
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(createdRaw, &created); err != nil {
		t.Fatal(err)
	}

	if _, err := member.Execute(context.Background(), localReq(t, "invite-withdraw", "m-w", membership.WithdrawParams{
		OperationID: "op-mw", TailnetID: "tn-w", InviteID: created.Invite.InviteID, Generation: "gen-w-1",
	})); membership.Code(err) != "AUTHORITY_REQUIRED" {
		t.Fatalf("member invite-withdraw got %q, want AUTHORITY_REQUIRED", membership.Code(err))
	}

	if _, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", "u-w", membership.WithdrawParams{
		OperationID: "op-uw", TailnetID: "tn-missing", InviteID: created.Invite.InviteID, Generation: "gen-w-1",
	})); membership.Code(err) != "MEMBERSHIP_NOT_INITIALIZED" {
		t.Fatalf("missing tailnet invite-withdraw got %q, want MEMBERSHIP_NOT_INITIALIZED", membership.Code(err))
	}

	if _, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", "unk-inv", membership.WithdrawParams{
		OperationID: "op-unk", TailnetID: "tn-w", InviteID: "no-such-invite", Generation: "gen-w-1",
	})); membership.Code(err) != "INVITE_INVALID" {
		t.Fatalf("unknown invite-withdraw got %q, want INVITE_INVALID", membership.Code(err))
	}

	if _, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", "wrong-gen", membership.WithdrawParams{
		OperationID: "op-wg", TailnetID: "tn-w", InviteID: created.Invite.InviteID, Generation: "gen-wrong",
	})); membership.Code(err) != "INVITE_GENERATION_MISMATCH" {
		t.Fatalf("wrong generation invite-withdraw got %q, want INVITE_GENERATION_MISMATCH", membership.Code(err))
	}

	if _, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", "reuse-create-op", membership.WithdrawParams{
		OperationID: "gen-w-1", TailnetID: "tn-w", InviteID: created.Invite.InviteID, Generation: "gen-w-1",
	})); membership.Code(err) != "OPERATION_CONFLICT" {
		t.Fatalf("reusing invite-create operationId for withdraw got %q, want OPERATION_CONFLICT", membership.Code(err))
	}

	withdrawParams := membership.WithdrawParams{
		OperationID: "op-withdraw-1",
		TailnetID:   "tn-w",
		InviteID:    created.Invite.InviteID,
		Generation:  "gen-w-1",
	}
	wRaw, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", "w1", withdrawParams))
	if err != nil {
		t.Fatalf("invite-withdraw failed: %v", err)
	}
	if err := membership.ValidateResult("invite-withdraw", wRaw); err != nil {
		t.Fatalf("ValidateResult(invite-withdraw) failed: %v", err)
	}
	if strings.Contains(string(wRaw), created.Invite.Token) {
		t.Fatal("invite-withdraw leaked invite token")
	}
	var wRes membership.WithdrawResult
	if err := json.Unmarshal(wRaw, &wRes); err != nil {
		t.Fatal(err)
	}
	if wRes.TailnetID != "tn-w" || wRes.SpaceID != "sub-space-w" || wRes.InviteID != created.Invite.InviteID ||
		wRes.Generation != "gen-w-1" || wRes.State != membership.InviteStateWithdrawn || !wRes.Withdrawn || wRes.Consumed ||
		wRes.Owner != "" || wRes.DeviceID != "" || wRes.Peer != "" || wRes.MasterPublic != "" || wRes.ServerPublic != "" {
		t.Fatalf("unexpected withdraw result: %+v", wRes)
	}

	wReplay, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", "w2", withdrawParams))
	if err != nil || string(wReplay) != string(wRaw) {
		t.Fatalf("withdraw replay mismatch: err=%v", err)
	}

	wConflict := withdrawParams
	wConflict.Generation = "gen-other"
	if _, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", "w3", wConflict)); membership.Code(err) != "OPERATION_CONFLICT" {
		t.Fatalf("withdraw replay conflict got %q, want OPERATION_CONFLICT", membership.Code(err))
	}

	wAgain := withdrawParams
	wAgain.OperationID = "op-withdraw-2"
	if _, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", "w4", wAgain)); err != nil {
		t.Fatalf("second distinct withdraw on already withdrawn invite failed: %v", err)
	}

	if rawRetry, err := authority.Execute(context.Background(), localReq(t, "invite-create", "c-replay-after-w", createParams)); membership.Code(err) != "INVITE_WITHDRAWN" || len(rawRetry) != 0 || strings.Contains(err.Error(), created.Invite.Token) {
		t.Fatalf("invite-create replay after withdraw got data=%s err=%v, want INVITE_WITHDRAWN without token", rawRetry, err)
	}
	changedCreate := createParams
	changedCreate.SpaceID = "other-space"
	if rawConflict, err := authority.Execute(context.Background(), localReq(t, "invite-create", "c-conflict-after-w", changedCreate)); membership.Code(err) != "OPERATION_CONFLICT" || len(rawConflict) != 0 || strings.Contains(err.Error(), created.Invite.Token) {
		t.Fatalf("invite-create conflict after withdraw got data=%s err=%v, want OPERATION_CONFLICT without token", rawConflict, err)
	}

	authority.Close()
	reopened, err := membership.Open(storePath, alice.sender(), alice.derive, nil)
	if err != nil {
		t.Fatalf("reopen after withdraw failed: %v", err)
	}
	defer reopened.Close()

	wReplayRestart, err := reopened.Execute(context.Background(), localReq(t, "invite-withdraw", "w-r", withdrawParams))
	if err != nil || string(wReplayRestart) != string(wRaw) {
		t.Fatalf("withdraw replay after restart mismatch: err=%v", err)
	}
	if _, err := reopened.Execute(context.Background(), localReq(t, "invite-create", "c-r-after-w", createParams)); membership.Code(err) != "INVITE_WITHDRAWN" {
		t.Fatalf("invite-create replay after restart+withdraw got %q, want INVITE_WITHDRAWN", membership.Code(err))
	}
	if _, err := reopened.Execute(context.Background(), localReq(t, "invite-create", "c-r-conflict", changedCreate)); membership.Code(err) != "OPERATION_CONFLICT" {
		t.Fatalf("invite-create conflict after restart+withdraw got %q, want OPERATION_CONFLICT", membership.Code(err))
	}
}

func TestWithdrawConsumedPreservesDeviceInfoAndDecisionsListing(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev")
	bob := newIdentity(t, "bob", "bob-dev")
	carol := newIdentity(t, "carol", "carol-dev")
	authority, storePath, auth := openAuthority(t, alice, "tn-rec")
	member := openMember(t, bob, auth, "tn-rec")

	bobPeer, err := bob.derive(auth.ServerPublic)
	if err != nil {
		t.Fatal(err)
	}
	carolPeer, err := carol.derive(auth.ServerPublic)
	if err != nil {
		t.Fatal(err)
	}
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	createInv := func(opID, spaceID string, bound *testIdentity, peer string) membership.InviteV3 {
		p := membership.CreateParams{
			OperationID: opID,
			TailnetID:   "tn-rec",
			SpaceID:     spaceID,
			ExpiresAtMs: expiry,
		}
		if bound != nil {
			p.BoundOwner = bound.owner
			p.BoundSubject = "sub-" + bound.owner
			p.BoundClientPublic = peer
		}
		raw, err := authority.Execute(context.Background(), localReq(t, "invite-create", "c-"+opID, p))
		if err != nil {
			t.Fatalf("create %s: %v", opID, err)
		}
		var out struct {
			Invite membership.InviteV3 `json:"invite"`
		}
		if err := json.Unmarshal(raw, &out); err != nil {
			t.Fatal(err)
		}
		return out.Invite
	}

	invOpen := createInv("gen-open", "tn-rec", nil, "")
	invRedeemed := createInv("gen-redeemed", "sub-a", &bob, bobPeer)
	invConsumedThenWithdrawn := createInv("gen-consumed-w", "sub-b", &carol, carolPeer)
	invWithdrawnUnconsumed := createInv("gen-w-only", "sub-c", nil, "")

	authority.Close()
	s := readStore(t, storePath)
	tn := s.Tailnets["tn-rec"]
	tn.Revision = 2
	tn.Members[bob.device] = membership.Member{
		Owner: bob.owner, DeviceID: bob.device, MasterPublic: bob.masterPub, ServerPublic: bob.serverPub,
		ClientPublicByServer: map[string]string{auth.ServerPublic: bobPeer}, Address: bob.addr, State: "active", Revision: 2,
	}
	tn.Members[carol.device] = membership.Member{
		Owner: carol.owner, DeviceID: carol.device, MasterPublic: carol.masterPub, ServerPublic: carol.serverPub,
		ClientPublicByServer: map[string]string{auth.ServerPublic: carolPeer}, Address: carol.addr, State: "active", Revision: 2,
	}

	r1 := tn.Invites[invRedeemed.InviteID]
	r1.State = membership.InviteStateRedeemed
	r1.Owner = bob.owner
	r1.DeviceID = bob.device
	r1.Peer = bobPeer
	r1.MasterPublic = bob.masterPub
	r1.ServerPublic = bob.serverPub
	tn.Invites[invRedeemed.InviteID] = r1

	r2 := tn.Invites[invConsumedThenWithdrawn.InviteID]
	r2.State = membership.InviteStateRedeemed
	r2.Owner = carol.owner
	r2.DeviceID = carol.device
	r2.Peer = carolPeer
	r2.MasterPublic = carol.masterPub
	r2.ServerPublic = carol.serverPub
	tn.Invites[invConsumedThenWithdrawn.InviteID] = r2
	writeStoreFile(t, storePath, s)

	reopened, err := membership.Open(storePath, alice.sender(), alice.derive, nil)
	if err != nil {
		t.Fatalf("reopen with consumed invites failed: %v", err)
	}
	defer reopened.Close()

	wConsumedRaw, err := reopened.Execute(context.Background(), localReq(t, "invite-withdraw", "w-carol", membership.WithdrawParams{
		OperationID: "op-w-carol",
		TailnetID:   "tn-rec",
		InviteID:    invConsumedThenWithdrawn.InviteID,
		Generation:  "gen-consumed-w",
	}))
	if err != nil {
		t.Fatalf("withdraw consumed invite failed: %v", err)
	}
	if err := membership.ValidateResult("invite-withdraw", wConsumedRaw); err != nil {
		t.Fatalf("ValidateResult(invite-withdraw consumed) failed: %v", err)
	}
	var wConsumed membership.WithdrawResult
	if err := json.Unmarshal(wConsumedRaw, &wConsumed); err != nil {
		t.Fatal(err)
	}
	if wConsumed.State != membership.InviteStateWithdrawn || !wConsumed.Withdrawn || !wConsumed.Consumed ||
		wConsumed.Owner != carol.owner || wConsumed.DeviceID != carol.device || wConsumed.Peer != carolPeer ||
		wConsumed.MasterPublic != carol.masterPub || wConsumed.ServerPublic != carol.serverPub {
		t.Fatalf("withdraw consumed lost device info: %+v", wConsumed)
	}

	if _, err := reopened.Execute(context.Background(), localReq(t, "invite-withdraw", "w-only", membership.WithdrawParams{
		OperationID: "op-w-only",
		TailnetID:   "tn-rec",
		InviteID:    invWithdrawnUnconsumed.InviteID,
		Generation:  "gen-w-only",
	})); err != nil {
		t.Fatalf("withdraw unconsumed invite failed: %v", err)
	}

	if _, err := member.Execute(context.Background(), localReq(t, "invite-decisions", "m-dec", membership.DecisionsParams{
		TailnetID: "tn-rec",
	})); membership.Code(err) != "AUTHORITY_REQUIRED" {
		t.Fatalf("member invite-decisions got %q, want AUTHORITY_REQUIRED", membership.Code(err))
	}
	if _, err := reopened.Execute(context.Background(), localReq(t, "invite-decisions", "u-dec", membership.DecisionsParams{
		TailnetID: "tn-missing",
	})); membership.Code(err) != "MEMBERSHIP_NOT_INITIALIZED" {
		t.Fatalf("missing tailnet invite-decisions got %q, want MEMBERSHIP_NOT_INITIALIZED", membership.Code(err))
	}
	if _, err := reopened.Execute(context.Background(), localReq(t, "invite-decisions", "bad-after", map[string]any{
		"tailnetId": "tn-rec", "after": "",
	})); membership.Code(err) != "BAD_REQUEST" {
		t.Fatalf("empty after invite-decisions got %q, want BAD_REQUEST", membership.Code(err))
	}

	decRaw, err := reopened.Execute(context.Background(), localReq(t, "invite-decisions", "dec-1", membership.DecisionsParams{
		TailnetID: "tn-rec",
	}))
	if err != nil {
		t.Fatalf("invite-decisions failed: %v", err)
	}
	if err := membership.ValidateResult("invite-decisions", decRaw); err != nil {
		t.Fatalf("ValidateResult(invite-decisions) failed: %v", err)
	}
	for _, secret := range []string{invOpen.Token, invRedeemed.Token, invConsumedThenWithdrawn.Token, invWithdrawnUnconsumed.Token} {
		if strings.Contains(string(decRaw), secret) {
			t.Fatal("invite-decisions leaked invite token")
		}
	}
	var decRes membership.InviteDecisionsResult
	if err := json.Unmarshal(decRaw, &decRes); err != nil {
		t.Fatal(err)
	}
	if decRes.Next != "" || len(decRes.Decisions) != 4 {
		t.Fatalf("decisions len=%d next=%q, want len=4 next=\"\"", len(decRes.Decisions), decRes.Next)
	}

	byID := map[string]membership.InviteDecision{}
	for idx, row := range decRes.Decisions {
		if idx > 0 && row.InviteID <= decRes.Decisions[idx-1].InviteID {
			t.Fatalf("decisions not sorted by inviteId: %+v", decRes.Decisions)
		}
		byID[row.InviteID] = row
	}

	if d := byID[invOpen.InviteID]; d.State != membership.InviteStateIssued || d.Generation != "gen-open" || d.SpaceID != "tn-rec" || d.DeviceID != "" {
		t.Fatalf("open decision mismatch: %+v", d)
	}
	if d := byID[invRedeemed.InviteID]; d.State != membership.InviteStateRedeemed || d.Generation != "gen-redeemed" || d.SpaceID != "sub-a" ||
		d.Owner != bob.owner || d.DeviceID != bob.device || d.Peer != bobPeer || d.MasterPublic != bob.masterPub || d.ServerPublic != bob.serverPub {
		t.Fatalf("redeemed decision mismatch: %+v", d)
	}
	if d := byID[invConsumedThenWithdrawn.InviteID]; d.State != membership.InviteStateWithdrawn || d.Generation != "gen-consumed-w" || d.SpaceID != "sub-b" ||
		d.Owner != carol.owner || d.DeviceID != carol.device || d.Peer != carolPeer || d.MasterPublic != carol.masterPub || d.ServerPublic != carol.serverPub {
		t.Fatalf("consumed-then-withdrawn decision mismatch: %+v", d)
	}
	if d := byID[invWithdrawnUnconsumed.InviteID]; d.State != membership.InviteStateWithdrawn || d.Generation != "gen-w-only" || d.SpaceID != "sub-c" || d.DeviceID != "" {
		t.Fatalf("unconsumed withdrawn decision mismatch: %+v", d)
	}

	if _, err := reopened.Execute(context.Background(), localReq(t, "tailnet-shutdown", "shut", membership.ShutdownParams{
		OperationID: "op-shut", TailnetID: "tn-rec", ExpectedRevision: 2, Confirmed: true, Reason: "org-delete",
	})); err != nil {
		t.Fatalf("tailnet-shutdown failed: %v", err)
	}
	closedDecRaw, err := reopened.Execute(context.Background(), localReq(t, "invite-decisions", "dec-closed", membership.DecisionsParams{
		TailnetID: "tn-rec",
	}))
	if err != nil {
		t.Fatalf("invite-decisions on closed tailnet failed: %v", err)
	}
	var closedDec membership.InviteDecisionsResult
	if err := json.Unmarshal(closedDecRaw, &closedDec); err != nil {
		t.Fatal(err)
	}
	for _, row := range closedDec.Decisions {
		if row.State != membership.InviteStateWithdrawn {
			t.Fatalf("after shutdown expected withdrawn state, got %+v", row)
		}
		if row.InviteID == invRedeemed.InviteID && row.DeviceID != bob.device {
			t.Fatalf("shutdown lost redeemed device info: %+v", row)
		}
	}
}

func TestInviteDecisionsPaginationAndConcurrentWithdrawOrdering(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev")
	authority, _, _ := openAuthority(t, alice, "tn-page")
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	emptyRaw, err := authority.Execute(context.Background(), localReq(t, "invite-decisions", "empty", membership.DecisionsParams{
		TailnetID: "tn-page",
	}))
	if err != nil {
		t.Fatalf("empty invite-decisions failed: %v", err)
	}
	var emptyRes membership.InviteDecisionsResult
	if err := json.Unmarshal(emptyRaw, &emptyRes); err != nil {
		t.Fatal(err)
	}
	if len(emptyRes.Decisions) != 0 || emptyRes.Next != "" {
		t.Fatalf("empty listing = %+v", emptyRes)
	}

	total := membership.MaxDecisionsPage + 15
	createdIDs := map[string]string{}
	for i := 0; i < total; i++ {
		gen := fmt.Sprintf("gen-page-%03d", i)
		raw, err := authority.Execute(context.Background(), localReq(t, "invite-create", fmt.Sprintf("c-%d", i), membership.CreateParams{
			OperationID: gen,
			TailnetID:   "tn-page",
			SpaceID:     "tn-page",
			ExpiresAtMs: expiry,
		}))
		if err != nil {
			t.Fatalf("create %d: %v", i, err)
		}
		var out struct {
			Invite membership.InviteV3 `json:"invite"`
		}
		if err := json.Unmarshal(raw, &out); err != nil {
			t.Fatal(err)
		}
		createdIDs[out.Invite.InviteID] = gen
	}

	var targetID, targetGen string
	for id, gen := range createdIDs {
		targetID, targetGen = id, gen
		break
	}
	var wg sync.WaitGroup
	errs := make(chan error, 12)
	for i := 0; i < 6; i++ {
		wg.Add(2)
		idx := i
		go func() {
			defer wg.Done()
			_, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", fmt.Sprintf("cw-%d", idx), membership.WithdrawParams{
				OperationID: fmt.Sprintf("op-cw-%d", idx),
				TailnetID:   "tn-page",
				InviteID:    targetID,
				Generation:  targetGen,
			}))
			if err != nil {
				errs <- err
			}
		}()
		go func() {
			defer wg.Done()
			_, err := authority.Execute(context.Background(), localReq(t, "invite-decisions", fmt.Sprintf("cd-%d", idx), membership.DecisionsParams{
				TailnetID: "tn-page",
			}))
			if err != nil {
				errs <- err
			}
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		t.Fatalf("concurrent withdraw/decisions error: %v", err)
	}

	seen := map[string]membership.InviteDecision{}
	after := ""
	pages := 0
	var lastID string
	for {
		params := membership.DecisionsParams{TailnetID: "tn-page", After: after}
		raw, err := authority.Execute(context.Background(), localReq(t, "invite-decisions", fmt.Sprintf("p-%d", pages), params))
		if err != nil {
			t.Fatalf("page %d failed: %v", pages, err)
		}
		if len(raw) > membership.MaxFrame-1024 {
			t.Fatalf("page %d exceeded frame bound: %d", pages, len(raw))
		}
		if err := membership.ValidateResult("invite-decisions", raw); err != nil {
			t.Fatalf("page %d ValidateResult failed: %v", pages, err)
		}
		var page membership.InviteDecisionsResult
		if err := json.Unmarshal(raw, &page); err != nil {
			t.Fatal(err)
		}
		pages++
		if len(page.Decisions) == 0 || len(page.Decisions) > membership.MaxDecisionsPage {
			t.Fatalf("page %d bad len=%d", pages, len(page.Decisions))
		}
		for _, row := range page.Decisions {
			if lastID != "" && row.InviteID <= lastID {
				t.Fatalf("non-ascending inviteId across pages: %q <= %q", row.InviteID, lastID)
			}
			if _, dup := seen[row.InviteID]; dup {
				t.Fatalf("duplicate inviteId %q", row.InviteID)
			}
			seen[row.InviteID] = row
			lastID = row.InviteID
		}
		if page.Next == "" {
			break
		}
		after = page.Next
	}
	if pages < 2 {
		t.Fatalf("expected multiple pages, got %d", pages)
	}
	if len(seen) != total {
		t.Fatalf("paginated total=%d, want %d", len(seen), total)
	}
	if seen[targetID].State != membership.InviteStateWithdrawn {
		t.Fatalf("concurrently withdrawn target state=%q, want withdrawn", seen[targetID].State)
	}

	pastEndRaw, err := authority.Execute(context.Background(), localReq(t, "invite-decisions", "past-end", membership.DecisionsParams{
		TailnetID: "tn-page",
		After:     "zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz",
	}))
	if err != nil {
		t.Fatalf("past-end invite-decisions failed: %v", err)
	}
	var pastEnd membership.InviteDecisionsResult
	if err := json.Unmarshal(pastEndRaw, &pastEnd); err != nil {
		t.Fatal(err)
	}
	if len(pastEnd.Decisions) != 0 || pastEnd.Next != "" {
		t.Fatalf("past-end decisions = %+v, want empty", pastEnd)
	}
}

func TestWithdrawValidationExpiredInviteAndResultValidators(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev")
	bob := newIdentity(t, "bob", "bob-dev")
	authority, storePath, auth := openAuthority(t, alice, "tn-edge")
	bobPeer, err := bob.derive(auth.ServerPublic)
	if err != nil {
		t.Fatal(err)
	}

	badWithdrawPayloads := []struct {
		name   string
		params map[string]any
	}{
		{"missing generation", map[string]any{"operationId": "w1", "tailnetId": "tn-edge", "inviteId": "i1"}},
		{"empty generation", map[string]any{"operationId": "w1", "tailnetId": "tn-edge", "inviteId": "i1", "generation": ""}},
		{"empty inviteId", map[string]any{"operationId": "w1", "tailnetId": "tn-edge", "inviteId": "", "generation": "g1"}},
		{"null generation", map[string]any{"operationId": "w1", "tailnetId": "tn-edge", "inviteId": "i1", "generation": nil}},
		{"unknown field", map[string]any{"operationId": "w1", "tailnetId": "tn-edge", "inviteId": "i1", "generation": "g1", "extra": true}},
	}
	for _, tc := range badWithdrawPayloads {
		if _, err := authority.Execute(context.Background(), localReq(t, "invite-withdraw", tc.name, tc.params)); membership.Code(err) != "BAD_REQUEST" {
			t.Fatalf("withdraw bad case %s got %q, want BAD_REQUEST", tc.name, membership.Code(err))
		}
	}

	createParams := membership.CreateParams{
		OperationID: "gen-exp-1",
		TailnetID:   "tn-edge",
		SpaceID:     "tn-edge",
		ExpiresAtMs: time.Now().Add(30 * time.Minute).UnixMilli(),
	}
	createdRaw, err := authority.Execute(context.Background(), localReq(t, "invite-create", "c-exp", createParams))
	if err != nil {
		t.Fatal(err)
	}
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(createdRaw, &created); err != nil {
		t.Fatal(err)
	}

	authority.Close()
	s := readStore(t, storePath)
	tn := s.Tailnets["tn-edge"]
	tn.Revision = 2
	tn.Members[bob.device] = membership.Member{
		Owner: bob.owner, DeviceID: bob.device, MasterPublic: bob.masterPub, ServerPublic: bob.serverPub,
		ClientPublicByServer: map[string]string{auth.ServerPublic: bobPeer}, Address: bob.addr, State: "active", Revision: 2,
	}
	inv := tn.Invites[created.Invite.InviteID]
	inv.ExpiresAtMs = time.Now().Add(-time.Minute).UnixMilli()
	inv.State = membership.InviteStateRedeemed
	inv.Owner = bob.owner
	inv.DeviceID = bob.device
	inv.Peer = bobPeer
	inv.MasterPublic = bob.masterPub
	inv.ServerPublic = bob.serverPub
	tn.Invites[created.Invite.InviteID] = inv
	writeStoreFile(t, storePath, s)

	reopened, err := membership.Open(storePath, alice.sender(), alice.derive, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer reopened.Close()

	wRaw, err := reopened.Execute(context.Background(), localReq(t, "invite-withdraw", "w-exp", membership.WithdrawParams{
		OperationID: "op-w-exp", TailnetID: "tn-edge", InviteID: created.Invite.InviteID, Generation: "gen-exp-1",
	}))
	if err != nil {
		t.Fatalf("withdraw expired consumed invite failed: %v", err)
	}
	var wRes membership.WithdrawResult
	if err := json.Unmarshal(wRaw, &wRes); err != nil {
		t.Fatal(err)
	}
	if !wRes.Withdrawn || !wRes.Consumed || wRes.DeviceID != bob.device {
		t.Fatalf("unexpected expired consumed withdraw result: %+v", wRes)
	}

	if _, err := reopened.Execute(context.Background(), localReq(t, "invite-create", "c-exp-replay", createParams)); membership.Code(err) != "INVITE_WITHDRAWN" {
		t.Fatalf("invite-create replay on consumed-then-withdrawn got %q, want INVITE_WITHDRAWN", membership.Code(err))
	}

	badWithdrawResults := []string{
		`{"tailnetId":"tn","spaceId":"tn","inviteId":"i","generation":"g","state":"withdrawn","withdrawn":true,"consumed":false,"owner":"","deviceId":"","peer":"","masterPublic":"","serverPublic":"","token":"leak"}`,
		`{"tailnetId":"tn","spaceId":"tn","inviteId":"i","generation":"g","state":"withdrawn","withdrawn":true,"consumed":true,"owner":"","deviceId":"","peer":"","masterPublic":"","serverPublic":""}`,
		`{"tailnetId":"tn","spaceId":"tn","inviteId":"i","generation":"g","state":"issued","withdrawn":true,"consumed":false,"owner":"","deviceId":"","peer":"","masterPublic":"","serverPublic":""}`,
	}
	for idx, raw := range badWithdrawResults {
		if err := membership.ValidateResult("invite-withdraw", []byte(raw)); err == nil {
			t.Fatalf("badWithdrawResults[%d] unexpectedly passed ValidateResult", idx)
		}
	}

	badDecisionsResults := []string{
		`{"decisions":[{"inviteId":"i","generation":"g","tailnetId":"tn","spaceId":"tn","state":"issued","owner":"","deviceId":"","peer":"","masterPublic":"","serverPublic":"","token":"leak"}],"next":""}`,
		`{"decisions":[{"inviteId":"i","generation":"g","tailnetId":"tn","spaceId":"tn","state":"claimed","owner":"","deviceId":"","peer":"","masterPublic":"","serverPublic":""}],"next":""}`,
		`{"decisions":[{"inviteId":"b","generation":"g1","tailnetId":"tn","spaceId":"tn","state":"issued","owner":"","deviceId":"","peer":"","masterPublic":"","serverPublic":""},{"inviteId":"a","generation":"g2","tailnetId":"tn","spaceId":"tn","state":"issued","owner":"","deviceId":"","peer":"","masterPublic":"","serverPublic":""}],"next":""}`,
		`{"decisions":[],"next":"orphan-cursor"}`,
	}
	for idx, raw := range badDecisionsResults {
		if err := membership.ValidateResult("invite-decisions", []byte(raw)); err == nil {
			t.Fatalf("badDecisionsResults[%d] unexpectedly passed ValidateResult", idx)
		}
	}
}

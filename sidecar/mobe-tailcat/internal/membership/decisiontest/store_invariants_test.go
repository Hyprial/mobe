package decisiontest

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"
)

func mustJSONBytes(t *testing.T, v any) json.RawMessage {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal("marshal failed")
	}
	return b
}

func writePrivate(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.WriteFile(path, data, 0600); err != nil {
		t.Fatal("write store failed")
	}
}

func seedAuthority(t *testing.T, tailnetID string) (string, membership.Sender) {
	t.Helper()
	return seedAuthorityKeys(t, tailnetID, key.NewNode(), key.NewNode())
}

func seedAuthorityKeys(t *testing.T, tailnetID string, srv, mst key.NodePrivate) (string, membership.Sender) {
	t.Helper()
	info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: srv.Public()}, RegionID: 1}
	addr := string(info.Addr())
	self := membership.Sender{Owner: "alice", DeviceID: "alice-dev", MasterPublic: mst.Public().String(), ServerPublic: srv.Public().String(), Address: addr}
	dir := filepath.Join(t.TempDir(), "auth")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal("mkdir failed")
	}
	path := filepath.Join(dir, "membership.json")
	m, err := membership.Open(path, self, nil, nil)
	if err != nil {
		t.Fatalf("v7 open failed: %s", membership.Code(err))
	}
	initParams := membership.InitParams{
		OperationID: "op-init-" + tailnetID, TailnetID: tailnetID,
		Authority: membership.Authority{Owner: self.Owner, DeviceID: self.DeviceID, MasterPublic: self.MasterPublic, ServerPublic: self.ServerPublic, Address: self.Address, ControlPort: 7448},
		Migration: membership.Migration{Source: "new", Completed: true},
		Members:   []membership.Member{{Owner: self.Owner, DeviceID: self.DeviceID, MasterPublic: self.MasterPublic, ServerPublic: self.ServerPublic, ClientPublicByServer: map[string]string{}, Address: self.Address, State: "active", Revision: 1}},
	}
	_, err = m.Execute(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: "membership-init", RequestID: "init", Params: mustJSONBytes(t, initParams)})
	m.Close()
	if err != nil {
		t.Fatalf("membership-init failed: %s", membership.Code(err))
	}
	return path, self
}

func openDecisionStore(t *testing.T, path string, self membership.Sender) *membership.DecisionStore {
	t.Helper()
	ds, err := membership.OpenDecisionStore(path, self)
	if err != nil {
		t.Fatalf("OpenDecisionStore failed: %s", membership.Code(err))
	}
	t.Cleanup(ds.Close)
	return ds
}

func assertDecisionsNoToken(t *testing.T, raw json.RawMessage, forbidden ...string) membership.InviteDecisionsResult {
	t.Helper()
	for _, secret := range forbidden {
		if secret != "" && bytes.Contains(raw, []byte(secret)) {
			t.Fatal("decisions leaked secret value")
		}
	}
	var obj struct {
		Decisions []map[string]any `json:"decisions"`
	}
	var out membership.InviteDecisionsResult
	if json.Unmarshal(raw, &obj) != nil || membership.Decode(raw, &out) != nil || out.Decisions == nil {
		t.Fatal("decode decisions failed")
	}
	for i, item := range obj.Decisions {
		for _, k := range []string{"token", "boundClientPublic", "boundOwner", "expiresAtMs"} {
			if _, ok := item[k]; ok {
				t.Fatalf("decision[%d] leaked %q", i, k)
			}
		}
	}
	return out
}

func mustStoreDecisions(t *testing.T, ds *membership.DecisionStore, tailnetID string, forbidden ...string) (json.RawMessage, membership.InviteDecisionsResult) {
	t.Helper()
	raw, err := ds.Decisions(tailnetID, "")
	if err != nil {
		t.Fatalf("Decisions failed: %s", membership.Code(err))
	}
	return raw, assertDecisionsNoToken(t, raw, forbidden...)
}

func mapAt(t *testing.T, m map[string]any, keys ...string) map[string]any {
	t.Helper()
	for _, k := range keys {
		next, ok := m[k].(map[string]any)
		if !ok {
			t.Fatalf("missing map key %q", k)
		}
		m = next
	}
	return m
}

func TestDecisionStoreExpiryAtDeadlineSurvivesReopen(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		const id = "tn-expiry"
		path, self := seedAuthority(t, id)
		ds := openDecisionStore(t, path, self)
		deadline := time.Now().Add(time.Hour)
		inv, err := ds.Create(membership.CreateParams{OperationID: "issue", TailnetID: id, SpaceID: id, ExpiresAtMs: deadline.UnixMilli()})
		if err != nil {
			t.Fatalf("Create failed: %s", membership.Code(err))
		}
		before := readFileBytes(t, path)
		check := func(want string) {
			t.Helper()
			_, page := mustStoreDecisions(t, ds, id, inv.Token)
			if len(page.Decisions) != 1 || page.Next != "" {
				t.Fatal("expected a single decision")
			}
			row := page.Decisions[0]
			if row.InviteID != inv.InviteID || row.Generation != "issue" || row.State != want || row.DeviceID != "" {
				t.Fatalf("decision state %q, want %q for the same unconsumed invitation", row.State, want)
			}
		}
		time.Sleep(time.Until(deadline) - time.Millisecond)
		check("issued")
		time.Sleep(time.Millisecond)
		check("expired")
		ds.Close()
		ds = openDecisionStore(t, path, self)
		check("expired")
		if !bytes.Equal(before, readFileBytes(t, path)) {
			t.Fatal("reading expiry rewrote the store")
		}
	})
}

func TestDecisionStoreLifecycleReplayWithdrawAndV7Refusal(t *testing.T) {
	const tailnetID = "tn-life"
	path, self := seedAuthority(t, tailnetID)
	exp, boundKey := time.Now().Add(30*time.Minute).UnixMilli(), newNodeKey()
	createParams := membership.CreateParams{OperationID: "gen-create-1", TailnetID: tailnetID, SpaceID: "space-a", ExpiresAtMs: exp, BoundOwner: "bob", BoundSubject: "sub-bob", BoundClientPublic: boundKey}

	ds := openDecisionStore(t, path, self)
	if _, out := mustStoreDecisions(t, ds, tailnetID); len(out.Decisions) != 0 || out.Next != "" {
		t.Fatalf("initial decisions len=%d next=%q", len(out.Decisions), out.Next)
	}
	inv, err := ds.Create(createParams)
	if err != nil || inv.Version != 3 || inv.TailnetID != tailnetID || inv.InviteID == "" || inv.Token == "" || inv.ExpiresAtMs != exp || inv.Authority.DeviceID != self.DeviceID {
		t.Fatalf("Create failed: %s", membership.Code(err))
	}
	firstBytes := mustJSONBytes(t, inv)
	if replay, err := ds.Create(createParams); err != nil || !bytes.Equal(mustJSONBytes(t, replay), firstBytes) {
		t.Fatalf("in-memory create replay failed: %s", membership.Code(err))
	}
	if _, out := mustStoreDecisions(t, ds, tailnetID, inv.Token, boundKey); len(out.Decisions) != 1 || out.Next != "" || out.Decisions[0].InviteID != inv.InviteID || out.Decisions[0].Generation != "gen-create-1" || out.Decisions[0].SpaceID != "space-a" || out.Decisions[0].BoundSubject != "sub-bob" || out.Decisions[0].State != membership.InviteStateIssued {
		t.Fatal("unexpected decision after create")
	}
	ds.Close()

	if v7, err := membership.Open(path, self, nil, nil); err == nil {
		v7.Close()
		t.Fatal("v7 Open accepted store containing generation")
	} else {
		requireCode(t, err, "MEMBERSHIP_STORE_INVALID")
	}

	ds = openDecisionStore(t, path, self)
	if replay, err := ds.Create(createParams); err != nil || !bytes.Equal(mustJSONBytes(t, replay), firstBytes) {
		t.Fatalf("reopened create replay failed: %s", membership.Code(err))
	}
	_, err = ds.Create(membership.CreateParams{OperationID: "gen-create-1", TailnetID: tailnetID, SpaceID: "space-other", ExpiresAtMs: exp, BoundOwner: "bob", BoundSubject: "sub-bob", BoundClientPublic: boundKey})
	requireCode(t, err, "OPERATION_CONFLICT")

	beforeDisk, err := os.ReadFile(path)
	if err != nil {
		t.Fatal("read store failed")
	}
	beforeDec, _ := mustStoreDecisions(t, ds, tailnetID, inv.Token, boundKey)
	_, err = ds.Withdraw(membership.WithdrawParams{OperationID: "op-wd-mismatch", TailnetID: tailnetID, InviteID: inv.InviteID, Generation: "gen-wrong"})
	requireCode(t, err, "INVITE_GENERATION_MISMATCH")
	if afterDisk, err := os.ReadFile(path); err != nil || !bytes.Equal(beforeDisk, afterDisk) {
		t.Fatal("generation mismatch mutated store on disk")
	}
	if afterDec, _ := mustStoreDecisions(t, ds, tailnetID, inv.Token, boundKey); !bytes.Equal(beforeDec, afterDec) {
		t.Fatal("generation mismatch mutated decisions")
	}

	wdParams := membership.WithdrawParams{OperationID: "op-wd-1", TailnetID: tailnetID, InviteID: inv.InviteID, Generation: "gen-create-1"}
	wantWd := membership.WithdrawResult{TailnetID: tailnetID, SpaceID: "space-a", InviteID: inv.InviteID, Generation: "gen-create-1", State: membership.InviteStateWithdrawn, Withdrawn: true}
	w1, err := ds.Withdraw(wdParams)
	if err != nil || w1 != wantWd {
		t.Fatalf("Withdraw failed: %s", membership.Code(err))
	}
	wdBytes := mustJSONBytes(t, w1)
	if w2, err := ds.Withdraw(wdParams); err != nil || !bytes.Equal(mustJSONBytes(t, w2), wdBytes) {
		t.Fatalf("in-memory withdraw repeat failed: %s", membership.Code(err))
	}
	_, err = ds.Create(createParams)
	requireCode(t, err, "INVITE_WITHDRAWN")
	_, err = ds.Withdraw(membership.WithdrawParams{OperationID: "op-wd-1", TailnetID: tailnetID, InviteID: inv.InviteID, Generation: "gen-other"})
	ds.Close()
	requireCode(t, err, "OPERATION_CONFLICT")

	ds = openDecisionStore(t, path, self)
	if w3, err := ds.Withdraw(wdParams); err != nil || !bytes.Equal(mustJSONBytes(t, w3), wdBytes) {
		t.Fatalf("reopened withdraw replay failed: %s", membership.Code(err))
	}
	if w4, err := ds.Withdraw(membership.WithdrawParams{OperationID: "op-wd-2", TailnetID: tailnetID, InviteID: inv.InviteID, Generation: "gen-create-1"}); err != nil || w4 != wantWd {
		t.Fatalf("reopened withdraw repeat failed: %s", membership.Code(err))
	}
	_, err = ds.Create(createParams)
	requireCode(t, err, "INVITE_WITHDRAWN")
	if _, out := mustStoreDecisions(t, ds, tailnetID, inv.Token, boundKey); len(out.Decisions) != 1 || out.Decisions[0].State != membership.InviteStateWithdrawn {
		t.Fatal("expected withdrawn decision after reopen")
	}
}

func TestDecisionStoreConcurrentCreateReadAndWithdraw(t *testing.T) {
	const tailnetID, creators, readers, withdrawers = "tn-race", 8, 6, 4
	path, self := seedAuthority(t, tailnetID)
	exp := time.Now().Add(30 * time.Minute).UnixMilli()
	ds := openDecisionStore(t, path, self)
	targetInv, err := ds.Create(membership.CreateParams{OperationID: "gen-target", TailnetID: tailnetID, SpaceID: "space-target", ExpiresAtMs: exp})
	if err != nil {
		ds.Close()
		t.Fatalf("target Create failed: %s", membership.Code(err))
	}
	sharedParams := membership.CreateParams{OperationID: "gen-shared", TailnetID: tailnetID, SpaceID: "space-shared", ExpiresAtMs: exp}
	wantWd := membership.WithdrawResult{TailnetID: tailnetID, SpaceID: "space-target", InviteID: targetInv.InviteID, Generation: "gen-target", State: membership.InviteStateWithdrawn, Withdrawn: true}

	created, start := make([]membership.InviteV3, creators), make(chan struct{})
	errCh, rawCh := make(chan string, creators+readers+withdrawers), make(chan json.RawMessage, readers*5)
	var wg sync.WaitGroup
	spawn := func(n int, fn func(int)) {
		for i := range n {
			wg.Add(1)
			go func(idx int) { defer wg.Done(); <-start; fn(idx) }(i)
		}
	}
	spawn(creators, func(idx int) {
		if inv, err := ds.Create(sharedParams); err != nil {
			errCh <- fmt.Sprintf("create[%d]: %s", idx, membership.Code(err))
		} else {
			created[idx] = inv
		}
	})
	spawn(readers, func(idx int) {
		for range 5 {
			if raw, err := ds.Decisions(tailnetID, ""); err != nil {
				errCh <- fmt.Sprintf("decisions[%d]: %s", idx, membership.Code(err))
				return
			} else {
				rawCh <- raw
			}
		}
	})
	spawn(withdrawers, func(idx int) {
		opID := []string{"op-wd-shared", "op-wd-shared", "op-wd-2", "op-wd-3"}[idx]
		if res, err := ds.Withdraw(membership.WithdrawParams{OperationID: opID, TailnetID: tailnetID, InviteID: targetInv.InviteID, Generation: "gen-target"}); err != nil {
			errCh <- fmt.Sprintf("withdraw[%d]: %s", idx, membership.Code(err))
		} else if res != wantWd {
			errCh <- fmt.Sprintf("withdraw[%d]: state=%s", idx, res.State)
		}
	})
	close(start)
	wg.Wait()
	ds.Close()
	close(errCh)
	close(rawCh)
	for msg := range errCh {
		t.Fatal(msg)
	}
	firstCreated := mustJSONBytes(t, created[0])
	for i := 1; i < creators; i++ {
		if !bytes.Equal(mustJSONBytes(t, created[i]), firstCreated) {
			t.Fatalf("creator[%d] returned differing InviteV3 bytes", i)
		}
	}
	for raw := range rawCh {
		assertDecisionsNoToken(t, raw, targetInv.Token, created[0].Token)
	}
	ds = openDecisionStore(t, path, self)
	_, finalOut := mustStoreDecisions(t, ds, tailnetID, targetInv.Token, created[0].Token)
	states := map[string]string{}
	for _, d := range finalOut.Decisions {
		states[d.InviteID] = d.State
	}
	if len(finalOut.Decisions) != 2 || states[targetInv.InviteID] != membership.InviteStateWithdrawn || states[created[0].InviteID] != membership.InviteStateIssued {
		t.Fatalf("unexpected final states len=%d target=%q shared=%q", len(finalOut.Decisions), states[targetInv.InviteID], states[created[0].InviteID])
	}
	if replay, err := ds.Create(sharedParams); err != nil || !bytes.Equal(mustJSONBytes(t, replay), firstCreated) {
		t.Fatalf("post-race create replay failed: %s", membership.Code(err))
	}
}

func TestDecisionStoreInvalidStoresRefusedWithoutRewriteOrLockLeak(t *testing.T) {
	const tailnetID = "tn-invalid"
	path, self := seedAuthority(t, tailnetID)
	exp, boundKey := time.Now().Add(30*time.Minute).UnixMilli(), newNodeKey()
	ds := openDecisionStore(t, path, self)
	inv, err := ds.Create(membership.CreateParams{OperationID: "gen-good", TailnetID: tailnetID, SpaceID: "space-good", ExpiresAtMs: exp, BoundOwner: "bob", BoundSubject: "sub-bob", BoundClientPublic: boundKey})
	ds.Close()
	if err != nil {
		t.Fatalf("Create failed: %s", membership.Code(err))
	}
	goodBytes, err := os.ReadFile(path)
	if err != nil {
		t.Fatal("read known-good store failed")
	}
	decodeRoot := func() map[string]any {
		d, root := json.NewDecoder(bytes.NewReader(goodBytes)), map[string]any{}
		d.UseNumber()
		if d.Decode(&root) != nil {
			t.Fatal("decode store map failed")
		}
		return root
	}
	writePrivate(t, path, mustJSONBytes(t, decodeRoot()))
	openDecisionStore(t, path, self).Close()
	writePrivate(t, path, goodBytes)

	type fixture struct {
		invites, row, operations, receipt, params, result map[string]any
	}
	mutations := map[string]func(fixture){
		"missing generation": func(f fixture) { delete(f.row, "generation") },
		"empty generation":   func(f fixture) { f.row["generation"] = "" },
		"duplicate generation": func(f fixture) {
			other := maps.Clone(f.row)
			other["inviteId"], other["token"] = "inv-dup", "tok-dup"
			f.invites["inv-dup"] = other
		},
		"missing scope":                  func(f fixture) { delete(f.row, "spaceId") },
		"unknown field":                  func(f fixture) { f.row["unknown"] = true },
		"missing expiry":                 func(f fixture) { delete(f.row, "expiresAtMs") },
		"expiry overflow":                func(f fixture) { f.row["expiresAtMs"] = membership.MaxNumber + 1 },
		"legacy state":                   func(f fixture) { f.row["state"] = "legacy" },
		"persisted expiry projection":    func(f fixture) { f.row["state"] = "expired" },
		"claimed state":                  func(f fixture) { f.row["state"] = "claimed" },
		"revoked state":                  func(f fixture) { f.row["state"] = "revoked" },
		"missing binding component":      func(f fixture) { delete(f.row, "boundClientPublic") },
		"v2 create result":               func(f fixture) { f.result["version"], f.result["owner"] = 2, "bob" },
		"wrong result token":             func(f fixture) { f.result["token"] = "tok-wrong" },
		"wrong result network":           func(f fixture) { f.result["tailnetId"] = "other" },
		"wrong request binding":          func(f fixture) { f.params["boundClientPublic"] = newNodeKey() },
		"wrong request scope":            func(f fixture) { f.params["spaceId"] = "other" },
		"mismatched receipt operationId": func(f fixture) { f.receipt["operationId"] = "op-other" },
		"mismatched request generation":  func(f fixture) { f.params["operationId"] = "gen-other" },
		"mismatched receipt generation": func(f fixture) {
			f.receipt["operationId"], f.params["operationId"] = "gen-other", "gen-other"
			delete(f.operations, "gen-good")
			f.operations["gen-other"] = f.receipt
		},
	}

	for name, mutate := range mutations {
		t.Run(name, func(t *testing.T) {
			root := decodeRoot()
			invs, ops := mapAt(t, root, "tailnets", tailnetID, "invites"), mapAt(t, root, "operations")
			op := mapAt(t, ops, "gen-good")
			mutate(fixture{invites: invs, row: mapAt(t, invs, inv.InviteID), operations: ops, receipt: op,
				params: mapAt(t, op, "request", "params"), result: mapAt(t, op, "result", "invite")})
			requireInvalidStore(t, path, self, mustJSONBytes(t, root))
			writePrivate(t, path, goodBytes)
			reopened := openDecisionStore(t, path, self)
			_, out := mustStoreDecisions(t, reopened, tailnetID, inv.Token, boundKey)
			reopened.Close()
			if len(out.Decisions) != 1 {
				t.Fatalf("reopened decisions count=%d, want 1", len(out.Decisions))
			}
		})
	}
}

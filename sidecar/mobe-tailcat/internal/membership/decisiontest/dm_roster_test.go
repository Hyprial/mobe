package decisiontest

import (
	"bytes"
	"context"
	"encoding/json"
	"net"
	"slices"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"
)

func dmRequest(t *testing.T, space string) membership.Request {
	t.Helper()
	return membership.Request{V: 8, Op: "dm-roster", RequestID: "read", Params: mustJSONBytes(t, membership.AdmissionFetchParams{TailnetID: "root", SpaceID: space})}
}

func TestDMRosterWire(t *testing.T) {
	data := mustJSONBytes(t, dmRequest(t, "root"))
	cmd, err := proto.ParseCommand(data)
	if err != nil || cmd.Membership == nil {
		t.Fatalf("missing v8 dm-roster: %v", err)
	}
	for _, bad := range [][]byte{
		bytes.Replace(data, []byte(`"v":8`), []byte(`"v":7`), 1),
		bytes.Replace(data, []byte(`"spaceId"`), []byte(`"owner":"bob","spaceId"`), 1),
		bytes.Replace(data, []byte(`"spaceId":"root"`), []byte(`"spaceId":""`), 1),
	} {
		if _, err := proto.ParseCommand(bad); err == nil {
			t.Fatal("accepted invalid roster request")
		}
	}
}

func dmPair(t *testing.T, bound, child bool) (*peerFixture, *membership.Manager, *membership.Manager) {
	t.Helper()
	f := newPeerFixture(t, bound)
	raw := f.exchange(t)
	if child {
		f.issue(t, "child", "child-issue", bound)
		raw = f.exchange(t)
	}
	server, client := dmServe(t, f, raw)
	return f, server, client
}

func dmServe(t *testing.T, f *peerFixture, raw json.RawMessage) (*membership.Manager, *membership.Manager) {
	t.Helper()
	var roster membership.Roster
	if err := json.Unmarshal(raw, &roster); err != nil {
		t.Fatal(err)
	}
	f.store.Close()
	server, err := membership.Open(f.path, f.authority, f.derive, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(server.Close)
	client := f.client(t, func(_ context.Context, pin membership.Authority) (net.Conn, error) {
		if pin != f.invite.Authority {
			t.Fatal("wrong authority pin")
		}
		a, b := net.Pipe()
		go server.ServeControl(b, f.peer)
		return a, nil
	})
	_, err = client.Execute(t.Context(), membership.Request{V: 8, Op: "membership-init", RequestID: "init", Params: mustJSONBytes(t, membership.InitParams{OperationID: "init", TailnetID: "root", Authority: f.invite.Authority, Migration: membership.Migration{Source: "new", Completed: true}, Members: []membership.Member{}})})
	if err != nil {
		t.Fatal(err)
	}
	if err := client.ApplyRoster(roster, time.Now()); err != nil {
		t.Fatal(err)
	}
	return server, client
}

func TestDMRosterUnavailable(t *testing.T) {
	_, _, client := dmPair(t, true, false)
	_, err := client.Execute(t.Context(), dmRequest(t, "root"))
	requireCode(t, err, "AUTHORITY_UNREACHABLE")
}

func dmProof(f *peerFixture, include bool) json.RawMessage {
	rows := []map[string]string{{"uid": "u.authority", "deviceId": f.authority.DeviceID, "addedAt": "a", "aclAddedAt": "a1"}}
	if include {
		rows = append(rows, map[string]string{"uid": "u.uid123", "deviceId": f.sender.DeviceID, "addedAt": "b", "aclAddedAt": "b1"})
	}
	raw, _ := json.Marshal(map[string]any{"scopeRevision": string(bytes.Repeat([]byte("c"), 64)), "seats": rows})
	return raw
}

func TestDMRosterPinnedReadAndWithdrawal(t *testing.T) {
	f, server, client := dmPair(t, true, true)
	before := readFileBytes(t, f.path)
	server.SetAdmissionDescriptionProvider(func(ctx context.Context, read membership.AdmissionRead, sender membership.Sender) (json.RawMessage, error) {
		if read.Query == nil || read.Query.TailnetRevision != 2 || read.Query.Authority.DeviceID != f.authority.DeviceID || len(read.Query.Grants) != 2 {
			return nil, &membership.Error{Value: "BAD_REQUEST"}
		}
		return dmProof(f, true), nil
	})
	request := dmRequest(t, "child")
	local, err := server.Execute(t.Context(), request)
	if err != nil {
		t.Fatal(err)
	}
	peer, err := client.Execute(t.Context(), request)
	if err != nil || !bytes.Equal(local, peer) {
		t.Fatalf("peer and authority disagree: %v", err)
	}
	if !bytes.Equal(before, readFileBytes(t, f.path)) {
		t.Fatal("read mutated authority")
	}
	var result membership.DMRoster
	if err := membership.DecodeFields(peer, &result); err != nil || result.TailnetRevision != 2 || len(result.Revision) != 64 || len(result.Members) != 2 || result.Members[1].UID != "u.uid123" || result.Members[1].MasterPublic != f.sender.MasterPublic || result.Members[1].Revision != result.Revision {
		t.Fatal("wrong roster")
	}
	for _, value := range []string{"inviteId", "generation", "boundSubject", f.invite.Token, f.peer, "address"} {
		if bytes.Contains(peer, []byte(value)) {
			t.Fatal("private state disclosed")
		}
	}
	_, err = client.Execute(t.Context(), dmRequest(t, "sibling"))
	requireCode(t, err, "MEMBER_UNKNOWN")
	transport := f.peer
	f.peer = newNodeKey()
	_, err = client.Execute(t.Context(), request)
	requireCode(t, err, "MEMBER_CONFLICT")
	f.peer = transport
	server.SetAdmissionDescriptionProvider(func(_ context.Context, _ membership.AdmissionRead, _ membership.Sender) (json.RawMessage, error) {
		_, err := server.Withdraw(membership.WithdrawParams{OperationID: "withdraw", TailnetID: "root", InviteID: f.invite.InviteID, Generation: "child-issue"})
		return dmProof(f, true), err
	})
	if _, err := client.Execute(t.Context(), request); err == nil {
		t.Fatal("withdrawal during read must invalidate reply")
	}
	_, err = client.Execute(t.Context(), request)
	requireCode(t, err, "MEMBER_UNKNOWN")
}

func TestDMRosterRefusesDeviceWithoutSeat(t *testing.T) {
	for _, bound := range []bool{true, false} {
		f, server, client := dmPair(t, bound, false)
		server.SetAdmissionDescriptionProvider(func(_ context.Context, _ membership.AdmissionRead, _ membership.Sender) (json.RawMessage, error) {
			return dmProof(f, false), nil
		})
		_, err := client.Execute(t.Context(), dmRequest(t, "root"))
		requireCode(t, err, "MEMBER_UNKNOWN")
	}
}

func markProof(f *peerFixture, mark string) json.RawMessage {
	return bytes.Replace(dmProof(f, true), []byte(`"uid":"u.uid123"`), []byte(`"uid":"u.uid123"`+mark), 1)
}

func TestDMRosterAdmitsAnUnboundDeviceOnlyWithTheAccountMark(t *testing.T) {
	f, server, client := dmPair(t, false, false)
	mark := ""
	server.SetAdmissionDescriptionProvider(func(_ context.Context, _ membership.AdmissionRead, _ membership.Sender) (json.RawMessage, error) {
		return markProof(f, mark), nil
	})
	for _, mark = range []string{
		"", `,"accountVerified":false`, `,"accountVerified":null`, `,"accountVerified":"true"`, `,"accountVerified":1`,
		`,"accountverified":true`, `,"accountChecked":true`, `,"accountVerified":true,"accountVerified":false`,
	} {
		if _, err := client.Execute(t.Context(), dmRequest(t, "root")); err == nil {
			t.Fatalf("admitted with mark %q", mark)
		}
	}
	mark = `,"accountVerified":true`
	data, err := client.Execute(t.Context(), dmRequest(t, "root"))
	if err != nil || !bytes.Contains(data, []byte("u.uid123")) || bytes.Contains(data, []byte("accountVerified")) {
		t.Fatalf("marked device: %s %v", data, err)
	}
	_, err = client.Execute(t.Context(), dmRequest(t, "sibling"))
	requireCode(t, err, "MEMBER_UNKNOWN")
	scope := membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"}
	evidence, err := server.RosterEvidence(scope, "")
	if err != nil || !evidence.Valid() || len(evidence.Query.Grants) != 0 {
		t.Fatalf("signed roster evidence changed: %v", err)
	}
	_, err = server.RosterEvidence(scope, f.sender.DeviceID)
	requireCode(t, err, "MEMBER_UNKNOWN")
}

func TestDMRosterMarkDoesNotOverrideABoundGrant(t *testing.T) {
	f := newPeerFixture(t, false)
	f.exchange(t)
	f.issue(t, "child", "child-issue", true)
	server, client := dmServe(t, f, f.exchange(t))
	const mark = `,"accountVerified":true`
	for _, claim := range []struct{ uid, mark, code string }{
		{"u.uid123", mark, ""}, {"u.uid123", "", "MEMBER_UNKNOWN"}, {"u.somebody", mark, "MEMBER_UNKNOWN"},
	} {
		server.SetAdmissionDescriptionProvider(func(_ context.Context, read membership.AdmissionRead, _ membership.Sender) (json.RawMessage, error) {
			if len(read.Query.Grants) != 2 {
				t.Errorf("got %d grants", len(read.Query.Grants))
			}
			return bytes.Replace(markProof(f, claim.mark), []byte("u.uid123"), []byte(claim.uid), 1), nil
		})
		_, err := client.Execute(t.Context(), dmRequest(t, "child"))
		if claim.code == "" && err != nil {
			t.Fatal(err)
		}
		if claim.code != "" {
			requireCode(t, err, claim.code)
		}
	}
}

func TestDMRosterRollbackAndRevocation(t *testing.T) {
	f, server, client := dmPair(t, true, false)
	server.SetAdmissionDescriptionProvider(func(_ context.Context, _ membership.AdmissionRead, _ membership.Sender) (json.RawMessage, error) {
		return dmProof(f, true), nil
	})
	req := dmRequest(t, "root")
	valid, err := client.Execute(t.Context(), req)
	if err != nil {
		t.Fatal(err)
	}
	for _, bad := range [][]byte{
		bytes.Replace(valid, []byte("u.uid123"), []byte("u.someone"), 1),
		bytes.Replace(valid, []byte(f.sender.ServerPublic), []byte(newNodeKey()), 1),
		bytes.Replace(valid, []byte(`"tailnetRevision":2`), []byte(`"tailnetRevision":1`), 1),
		bytes.Replace(valid, []byte(`"active"`), []byte(`"tombstone"`), 1),
	} {
		if membership.ValidateResult("dm-roster", bad) == nil {
			t.Fatal("accepted tampered roster")
		}
	}
	raw, err := server.Execute(t.Context(), membership.Request{V: 8, Op: "roster-fetch", RequestID: "fetch", Params: mustJSONBytes(t, membership.FetchParams{TailnetID: "root"})})
	if err != nil {
		t.Fatal(err)
	}
	var local membership.Roster
	if err = json.Unmarshal(raw, &local); err != nil {
		t.Fatal(err)
	}
	local.Revision++
	if err = client.ApplyRoster(local, time.Now()); err != nil {
		t.Fatal(err)
	}
	_, err = client.Execute(t.Context(), req)
	requireCode(t, err, "ROSTER_ROLLBACK")
	_, err = server.Execute(t.Context(), membership.Request{V: 8, Op: "member-revoke", RequestID: "revoke", Params: mustJSONBytes(t, membership.RevokeParams{
		OperationID: "revoke", TailnetID: "root", DeviceIDs: []string{f.sender.DeviceID}, ExpectedRevision: 2, Confirmed: true, Reason: "test",
	})})
	if err != nil {
		t.Fatal(err)
	}
	_, err = client.Execute(t.Context(), req)
	requireCode(t, err, "MEMBER_REVOKED")
}

func TestDMRosterAfterClientAnnouncement(t *testing.T) {
	f, server, client := dmPair(t, true, false)
	server.SetAdmissionDescriptionProvider(func(context.Context, membership.AdmissionRead, membership.Sender) (json.RawMessage, error) {
		return dmProof(f, true), nil
	})
	announced := make(chan struct{}, 1)
	server.SetHooks(func(id string, rev uint64, code string) {
		if id == "root" && rev == 3 && code == "" {
			select {
			case announced <- struct{}{}:
			default:
			}
		}
	}, nil)
	refreshed := make(chan struct{}, 1)
	client.SetHooks(func(id string, rev uint64, code string) {
		if id == "root" && rev == 3 && code == "" {
			select {
			case refreshed <- struct{}{}:
			default:
			}
		}
	}, nil)
	ctx, stop := context.WithCancel(t.Context())
	done := make(chan struct{})
	go func() {
		defer close(done)
		client.Run(ctx)
	}()
	defer func() {
		stop()
		<-done
	}()
	select {
	case <-announced:
	case <-time.After(5 * time.Second):
		t.Fatal("startup did not announce the joining device's missing client key")
	}
	select {
	case <-refreshed:
	case <-time.After(5 * time.Second):
		t.Fatal("announced membership revision still missing on the joining device")
	}
	data, err := client.Execute(t.Context(), dmRequest(t, "root"))
	var roster membership.DMRoster
	if err != nil || membership.DecodeFields(data, &roster) != nil || roster.TailnetRevision != 3 || len(roster.Members) != 2 {
		t.Fatalf("DM roster unavailable after announcement: %v", err)
	}
}

func TestJoiningDMRosterBeforeFirstTick(t *testing.T) {
	checkJoiningDMRoster(t, rosterTiming{})
}

func TestJoiningDMRosterWhileAnotherAuthorityIsSlow(t *testing.T) {
	t.Run("new authority", func(t *testing.T) { checkJoiningDMRoster(t, rosterTiming{busy: true}) })
	t.Run("duplicate while fetching", func(t *testing.T) { checkJoiningDMRoster(t, rosterTiming{busy: true, repeat: true}) })
	t.Run("startup announcement", func(t *testing.T) { checkJoiningDMRoster(t, rosterTiming{busy: true, startup: true}) })
}

type rosterTiming struct {
	busy, repeat, startup bool
}

func checkJoiningDMRoster(t *testing.T, timing rosterTiming) {
	synctest.Test(t, func(t *testing.T) {
		f, server, _ := dmPair(t, true, false)
		server.SetAdmissionDescriptionProvider(func(context.Context, membership.AdmissionRead, membership.Sender) (json.RawMessage, error) {
			return dmProof(f, true), nil
		})
		slow := newPeerFixture(t, true).invite.Authority
		var stalled, dials, holdOnDial atomic.Int32
		release := make(chan struct{})
		client := f.client(t, func(ctx context.Context, pin membership.Authority) (net.Conn, error) {
			switch pin {
			case slow:
				stalled.Add(1)
				<-ctx.Done()
				return nil, ctx.Err()
			case f.invite.Authority:
				if dials.Add(1) == holdOnDial.Load() {
					select {
					case <-release:
					case <-ctx.Done():
						return nil, ctx.Err()
					}
				}
				a, b := net.Pipe()
				go server.ServeControl(b, f.peer)
				return a, nil
			default:
				t.Error("unexpected authority")
				return nil, context.Canceled
			}
		})
		execute := func(op string, params any) json.RawMessage {
			t.Helper()
			data, err := client.Execute(t.Context(), membership.Request{V: 8, Op: op, RequestID: op, Params: mustJSONBytes(t, params)})
			if err != nil {
				t.Fatalf("%s: %v", op, err)
			}
			return data
		}
		initNetwork := func(id string, pin membership.Authority) {
			t.Helper()
			execute("membership-init", membership.InitParams{
				OperationID: "init-" + id, TailnetID: id, Authority: pin,
				Migration: membership.Migration{Source: "new", Completed: true}, Members: []membership.Member{},
			})
		}
		var wantStalled int32
		if timing.busy {
			initNetwork("unrelated", slow)
			wantStalled = 1
		}
		if timing.startup {
			initNetwork("root", f.invite.Authority)
		}
		ctx, stop := context.WithCancel(t.Context())
		defer stop()
		start := time.Now()
		go client.Run(ctx)
		synctest.Wait()
		if stalled.Load() != wantStalled {
			t.Fatal("unexpected number of unrelated fetches")
		}

		announce := membership.AnnounceParams{
			OperationID: "join", TailnetID: "root", Address: f.sender.Address, ClientPublicByServer: map[string]string{},
		}
		if !timing.startup {
			initNetwork("root", f.invite.Authority)
			execute("roster-fetch", membership.FetchParams{TailnetID: "root"})
			wantDials := dials.Load() + 2
			if timing.repeat {
				holdOnDial.Store(wantDials)
			}
			execute("member-announce", announce)
			synctest.Wait()
			if dials.Load() != wantDials {
				t.Fatal("expected one announcement and one roster fetch")
			}
		}
		if !time.Now().Equal(start) {
			t.Fatal("the announced roster should start loading without waiting for a timer")
		}
		if timing.repeat {
			execute("member-announce", announce)
			_, err := client.Execute(t.Context(), dmRequest(t, "root"))
			requireCode(t, err, "ROSTER_ROLLBACK")
			before := dials.Load()
			time.Sleep(2 * time.Second)
			synctest.Wait()
			if dials.Load() != before {
				t.Fatal("a duplicate announcement started a parallel fetch")
			}
			close(release)
			synctest.Wait()
			time.Sleep(2 * time.Second)
			synctest.Wait()
			if dials.Load() != before {
				t.Fatal("a duplicate announcement triggered a redundant fetch")
			}
		}
		raw := execute("dm-roster", membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"})
		var result membership.DMRoster
		if membership.DecodeFields(raw, &result) != nil || result.TailnetRevision != 3 || len(result.Members) != 2 {
			t.Fatal("expected both verified identities at the announced revision")
		}
		if stalled.Load() != wantStalled {
			t.Fatal("the announcement triggered an unrelated roster fetch")
		}
	})
}

func TestAnnounceReceiptAloneDoesNotAdmitDM(t *testing.T) {
	f, server, client := dmPair(t, true, false)
	server.SetAdmissionDescriptionProvider(func(context.Context, membership.AdmissionRead, membership.Sender) (json.RawMessage, error) {
		return dmProof(f, true), nil
	})
	announce := membership.AnnounceParams{OperationID: "join-announce", TailnetID: "root", Address: f.sender.Address, ClientPublicByServer: map[string]string{}}
	request := membership.Request{V: 8, Op: "member-announce", RequestID: "announce", Params: mustJSONBytes(t, announce)}
	if _, err := client.Execute(t.Context(), request); err != nil {
		t.Fatal(err)
	}
	_, err := client.Execute(t.Context(), dmRequest(t, "root"))
	requireCode(t, err, "ROSTER_ROLLBACK")
	fetch := membership.Request{V: 8, Op: "roster-fetch", RequestID: "fetch", Params: mustJSONBytes(t, membership.FetchParams{TailnetID: "root"})}
	if _, err := client.Execute(t.Context(), fetch); err != nil {
		t.Fatal(err)
	}
	if _, err := client.Execute(t.Context(), dmRequest(t, "root")); err != nil {
		t.Fatal(err)
	}
}

func TestDMRosterLoadsANewerRevisionAtOnce(t *testing.T) {
	for _, during := range []string{"prompt", "slow", "stalled", "changed-again", "revoked"} {
		t.Run(during, func(t *testing.T) { readAfterRosterChange(t, during) })
	}
}

func readAfterRosterChange(t *testing.T, during string) {
	synctest.Test(t, func(t *testing.T) {
		f, server, _ := dmPair(t, true, false)
		server.SetAdmissionDescriptionProvider(func(context.Context, membership.AdmissionRead, membership.Sender) (json.RawMessage, error) {
			return dmProof(f, true), nil
		})
		var dials, slowAfter, changeAt atomic.Int32
		slowAfter.Store(1 << 30)
		var change func()
		client := f.client(t, func(ctx context.Context, _ membership.Authority) (net.Conn, error) {
			dial := dials.Add(1)
			if dial == changeAt.Load() {
				change()
			}
			if n := dial - slowAfter.Load(); n == 2 || (n == 1 && during == "slow") {
				select {
				case <-time.After(membership.Timeout - 2*time.Second):
				case <-ctx.Done():
					return nil, ctx.Err()
				}
			}
			a, b := net.Pipe()
			go server.ServeControl(b, f.peer)
			return a, nil
		})
		execute := func(m *membership.Manager, op string, params any) json.RawMessage {
			t.Helper()
			data, err := m.Execute(t.Context(), membership.Request{V: 8, Op: op, RequestID: op, Params: mustJSONBytes(t, params)})
			if err != nil {
				t.Fatalf("%s: %v", op, err)
			}
			return data
		}
		revision := func(data json.RawMessage) uint64 {
			t.Helper()
			var roster struct {
				Revision uint64 `json:"revision"`
			}
			if err := json.Unmarshal(data, &roster); err != nil {
				t.Fatal(err)
			}
			return roster.Revision
		}
		execute(client, "membership-init", membership.InitParams{
			OperationID: "init-client", TailnetID: "root", Authority: f.invite.Authority,
			Migration: membership.Migration{Source: "new", Completed: true}, Members: []membership.Member{},
		})
		ctx, stop := context.WithCancel(t.Context())
		defer stop()
		go client.Run(ctx)
		synctest.Wait()
		time.Sleep(2 * time.Second)
		synctest.Wait()
		execute(client, "dm-roster", membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"})

		fetch := membership.FetchParams{TailnetID: "root"}
		old := revision(execute(server, "roster-fetch", fetch))
		execute(server, "member-announce", membership.AnnounceParams{
			OperationID: "authority-moved", TailnetID: "root", Address: f.authority.Address, ClientPublicByServer: map[string]string{},
		})
		current := revision(execute(server, "roster-fetch", fetch))
		if current <= old {
			t.Fatal("the authority's roster did not move")
		}

		if during == "changed-again" || during == "revoked" {
			var public key.NodePublic
			if err := public.UnmarshalText([]byte(f.sender.ServerPublic)); err != nil {
				t.Fatal(err)
			}
			moved := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: public}, RegionID: 2}
			change = func() {
				conn, remote := net.Pipe()
				defer conn.Close()
				go server.ServeControl(remote, f.peer)
				err := json.NewEncoder(conn).Encode(membership.Request{
					V: membership.PeerVersion, Op: "member-announce", RequestID: "moved", Sender: &f.sender,
					Params: mustJSONBytes(t, membership.AnnounceParams{
						OperationID: "member-moved", TailnetID: "root", Address: string(moved.Addr()),
						ClientPublicByServer: map[string]string{f.authority.ServerPublic: f.peer},
					}),
				})
				var reply membership.Response
				if err != nil || json.NewDecoder(conn).Decode(&reply) != nil || reply.Code != "" || reply.Data == nil {
					t.Errorf("announcement during the load: %v %s", err, reply.Code)
				}
			}
			if during == "revoked" {
				change = func() {
					execute(server, "member-revoke", membership.RevokeParams{
						OperationID: "revoke", TailnetID: "root", DeviceIDs: []string{f.sender.DeviceID}, ExpectedRevision: current, Confirmed: true, Reason: "test",
					})
					var removed membership.Roster
					if err := json.Unmarshal(execute(server, "roster-fetch", fetch), &removed); err != nil {
						t.Error(err)
					}
					if err := client.ApplyRoster(removed, time.Now()); err != nil {
						t.Errorf("the roster without this device was not applied: %v", err)
					}
				}
			}
			before := dials.Load()
			changeAt.Store(before + 2)
			data, err := client.Execute(t.Context(), dmRequest(t, "root"))
			code := "ROSTER_ROLLBACK"
			if during == "revoked" {
				code = "MEMBER_REVOKED"
			}
			requireCode(t, err, code)
			if data != nil {
				t.Error("an answer older than the loaded roster was returned")
			}
			if latest := revision(execute(server, "roster-fetch", fetch)); latest <= current {
				t.Fatal("the authority's roster did not move again")
			}
			data, err = client.Execute(t.Context(), dmRequest(t, "root"))
			if during == "revoked" {
				requireCode(t, err, "MEMBER_REVOKED")
			} else if err != nil {
				t.Errorf("read after the load: %v", err)
			}
			if (during == "revoked") != (data == nil) {
				t.Error("unexpected answer after the load")
			}
			return
		}

		if during == "slow" || during == "stalled" {
			start, before := time.Now(), dials.Load()
			slowAfter.Store(before)
			_, err := client.Execute(t.Context(), dmRequest(t, "root"))
			requireCode(t, err, "ROSTER_ROLLBACK")
			if n := dials.Load() - before; n != 2 {
				t.Errorf("%d connections for a read and a load", n)
			}
			limit := membership.Timeout
			if during == "stalled" {
				limit = 5 * time.Second
			}
			if spent := time.Since(start); spent > limit {
				t.Errorf("the read took %s, limit %s", spent, limit)
			}
			return
		}

		const readers = 5
		start, before := time.Now(), dials.Load()
		results := make(chan error, readers)
		for range readers {
			go func() {
				data, err := client.Execute(t.Context(), dmRequest(t, "root"))
				var roster membership.DMRoster
				if err == nil {
					err = membership.DecodeFields(data, &roster)
				}
				if err == nil && roster.TailnetRevision != current {
					err = context.Canceled
				}
				results <- err
			}()
		}
		for range readers {
			if err := <-results; err != nil {
				t.Errorf("read after a roster change: %v", err)
			}
		}
		if !time.Now().Equal(start) {
			t.Error("the read waited for a timer")
		}
		if loads := dials.Load() - before - readers; loads > 1 {
			t.Errorf("%d roster loads for one revision", loads)
		}
	})
}

func TestRosterFetchIsTriedAgainSoonAfterAFailure(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		f, server, _ := dmPair(t, true, false)
		server.SetAdmissionDescriptionProvider(func(context.Context, membership.AdmissionRead, membership.Sender) (json.RawMessage, error) {
			return dmProof(f, true), nil
		})
		var away atomic.Bool
		var mu sync.Mutex
		var dials []time.Duration
		taken := func() []time.Duration {
			mu.Lock()
			defer mu.Unlock()
			out := dials
			dials = nil
			return out
		}
		start := time.Now()
		client := f.client(t, func(context.Context, membership.Authority) (net.Conn, error) {
			if away.Load() {
				mu.Lock()
				dials = append(dials, time.Since(start))
				mu.Unlock()
				return nil, net.ErrClosed
			}
			a, b := net.Pipe()
			go server.ServeControl(b, f.peer)
			return a, nil
		})
		if _, err := client.Execute(t.Context(), membership.Request{V: 8, Op: "membership-init", RequestID: "init", Params: mustJSONBytes(t, membership.InitParams{
			OperationID: "init", TailnetID: "root", Authority: f.invite.Authority,
			Migration: membership.Migration{Source: "new", Completed: true}, Members: []membership.Member{},
		})}); err != nil {
			t.Fatal(err)
		}
		ctx, stop := context.WithCancel(t.Context())
		defer stop()
		go client.Run(ctx)
		until := func(at time.Duration) {
			time.Sleep(at - time.Since(start))
			synctest.Wait()
		}
		read := func() error {
			_, err := client.Execute(t.Context(), dmRequest(t, "root"))
			return err
		}
		local := func() error {
			_, err := client.RosterEvidence(membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"}, "")
			return err
		}
		until(30 * time.Second)
		if err := read(); err != nil {
			t.Fatal(err)
		}

		away.Store(true)
		until(61 * time.Second)
		if failed := taken(); len(failed) != 1 {
			t.Fatalf("expected the regular fetch to fail once, got %v", failed)
		}
		if err := local(); err != nil {
			t.Errorf("a roster within its lease was refused before the next try: %v", err)
		}
		away.Store(false)
		if err := read(); err != nil {
			t.Errorf("a read was refused although the authority answers again: %v", err)
		}

		until(63 * time.Second)
		away.Store(true)
		until(118 * time.Second)
		if err := local(); err != nil {
			t.Fatalf("the next try did not clear the failure: %v", err)
		}
		taken()
		until(179 * time.Second)
		seconds := []int{}
		for _, at := range taken() {
			seconds = append(seconds, int(at.Seconds()))
		}
		if want := []int{120, 122, 126, 134}; !slices.Equal(seconds, want) {
			t.Errorf("fetches at %v seconds, want %v", seconds, want)
		}
		requireCode(t, local(), "AUTHORITY_UNREACHABLE")
		until(239 * time.Second)
		if failed := taken(); len(failed) != 1 {
			t.Errorf("after the tries only the regular fetch runs, got %v", failed)
		}
		requireCode(t, local(), "AUTHORITY_UNREACHABLE")
		away.Store(false)
		until(241 * time.Second)
		if err := read(); err != nil {
			t.Errorf("the regular fetch did not recover: %v", err)
		}
	})
}

func TestRosterRetryWindow(t *testing.T) {
	for name, silent := range map[string]bool{"no answer": true, "refusal": false} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				f, server, _ := dmPair(t, true, false)
				var failing atomic.Bool
				var dials atomic.Int32
				client := f.client(t, func(ctx context.Context, _ membership.Authority) (net.Conn, error) {
					a, b := net.Pipe()
					if !failing.Load() {
						go server.ServeControl(b, f.peer)
						return a, nil
					}
					dials.Add(1)
					if silent {
						<-ctx.Done()
						return nil, ctx.Err()
					}
					go func() {
						defer b.Close()
						var asked membership.Request
						if json.NewDecoder(b).Decode(&asked) == nil {
							_ = json.NewEncoder(b).Encode(membership.Response{V: asked.V, Event: "error", RequestID: asked.RequestID, Op: asked.Op, Code: "AUTHORITY_UNREACHABLE"})
						}
					}()
					return a, nil
				})
				if _, err := client.Execute(t.Context(), membership.Request{V: 8, Op: "membership-init", RequestID: "init", Params: mustJSONBytes(t, membership.InitParams{
					OperationID: "init", TailnetID: "root", Authority: f.invite.Authority,
					Migration: membership.Migration{Source: "new", Completed: true}, Members: []membership.Member{},
				})}); err != nil {
					t.Fatal(err)
				}
				start := time.Now()
				ctx, stop := context.WithCancel(t.Context())
				defer stop()
				go client.Run(ctx)
				local := func(at time.Duration) error {
					time.Sleep(at - time.Since(start))
					synctest.Wait()
					_, err := client.RosterEvidence(membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"}, "")
					return err
				}
				if err := local(30 * time.Second); err != nil {
					t.Fatal(err)
				}
				failing.Store(true)
				if !silent {
					requireCode(t, local(61*time.Second), "AUTHORITY_UNREACHABLE")
					requireCode(t, local(119*time.Second), "AUTHORITY_UNREACHABLE")
					if got := dials.Load(); got != 1 {
						t.Errorf("a refusal the authority sent was tried again: %d fetches", got)
					}
					return
				}
				if err := local(150 * time.Second); err != nil {
					t.Errorf("refused before the tries were used up: %v", err)
				}
				requireCode(t, local(196*time.Second), "AUTHORITY_UNREACHABLE")
				if got := dials.Load(); got < 4 {
					t.Errorf("want at least 4 fetches, got %d", got)
				}
			})
		})
	}
}

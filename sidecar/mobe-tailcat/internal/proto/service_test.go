package proto

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"testing"
)

func TestServiceCommandsClosedSchema(t *testing.T) {
	valid := []struct {
		line string
		op   string
	}{
		{`{"v":7,"op":"map-service","requestId":"req-map","name":"api","deviceId":"sub2api","address":"tcPlaceholderAddressNotASecret","serverPublic":"nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","remotePort":8080,"recordGeneration":7,"localPort":0}`, "map-service"},
		{`{"v":7,"op":"unmap-service","requestId":"req-unmap","name":"api"}`, "unmap-service"},
		{`{"v":7,"op":"service-status","requestId":"req-status"}`, "service-status"},
	}
	for _, tc := range valid {
		command, err := ParseCommand([]byte(tc.line))
		if err != nil {
			t.Fatalf("ParseCommand(%s): %v", tc.op, err)
		}
		if command.Op != tc.op || command.RequestID == "" {
			t.Fatalf("bad command: %+v", command)
		}
	}

	invalid := []string{
		`{"v":7,"op":"map-service","requestId":"req","name":"api","deviceId":"sub2api","address":"tcX","serverPublic":"nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","remotePort":8080,"recordGeneration":1,"localPort":80}`,
		`{"v":7,"op":"map-service","requestId":"req","name":"API","deviceId":"sub2api","address":"tcX","serverPublic":"nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","remotePort":8080,"recordGeneration":1,"localPort":18080}`,
		`{"v":7,"op":"map-service","requestId":"req","name":"api","deviceId":"sub2api","address":"tcX","serverPublic":"nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","remotePort":true,"recordGeneration":1,"localPort":18080}`,
		`{"v":7,"op":"map-service","requestId":"req","name":"api","deviceId":"sub2api","address":"tcX","serverPublic":"nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","remotePort":8080,"recordGeneration":0,"localPort":18080}`,
		`{"v":7,"op":"unmap-service","requestId":"","name":"api"}`,
		`{"v":7,"op":"service-status","requestId":"req","extra":1}`,
	}
	for _, line := range invalid {
		if _, err := ParseCommand([]byte(line)); err == nil || !IsProtocolError(err) {
			t.Fatalf("accepted invalid service command %s: %v", line, err)
		}
	}
}

func TestServiceEventsRoundTripAndRequiredNulls(t *testing.T) {
	mapping := ServiceMapping{
		Name: "api", DeviceID: "sub2api", RemotePort: 8080,
		RecordGeneration: 7, LocalPort: 18080, ActiveConnections: 0,
		Path: "unknown", LastDialState: "unknown",
	}
	events := []Event{
		ServiceMapped("req-map", mapping),
		ServiceUnmapped("req-unmap", "api", true),
		ServiceStatus("req-status", []ServiceMapping{}),
		ServiceFailed("req-fail", "service-status", nil, CodeInternal, "safe failure"),
	}
	for _, event := range events {
		encoded, err := json.Marshal(event)
		if err != nil {
			t.Fatal(err)
		}
		parsed, err := ParseEvent(encoded)
		if err != nil {
			t.Fatalf("ParseEvent(%s): %v", encoded, err)
		}
		if parsed.RequestID != event.RequestID {
			t.Fatalf("request correlation changed: %+v", parsed)
		}
		if event.Event == "service-status" && !reflect.DeepEqual(*parsed.Services, []ServiceMapping{}) {
			t.Fatalf("services must be present and empty: %s", encoded)
		}
		if event.Event == "service-failed" {
			var raw map[string]any
			_ = json.Unmarshal(encoded, &raw)
			if _, present := raw["name"]; !present || raw["name"] != nil {
				t.Fatalf("status failure must carry name:null: %s", encoded)
			}
		}
	}
}

func TestServiceEventRejectsMalformedMapping(t *testing.T) {
	base := `{"v":7,"event":"service-mapped","requestId":"req","service":{"name":"api","deviceId":"sub2api","remotePort":8080,"recordGeneration":1,"localPort":18080,"activeConnections":0,"path":"unknown","pathDetail":null,"observedAtMs":null,"lastDialState":"unknown","lastDialMs":null,"lastError":null,"lastErrorAtMs":null}}`
	if _, err := ParseEvent([]byte(base)); err != nil {
		t.Fatalf("valid mapping rejected: %v", err)
	}
	invalid := []string{
		`{"v":7,"event":"service-mapped","requestId":"req","service":{"name":"api","deviceId":"sub2api","remotePort":8080,"recordGeneration":1,"localPort":80,"activeConnections":0,"path":"unknown","pathDetail":null,"observedAtMs":null,"lastDialState":"unknown","lastDialMs":null,"lastError":null,"lastErrorAtMs":null}}`,
		`{"v":7,"event":"service-status","requestId":"req","services":null}`,
		`{"v":7,"event":"service-failed","requestId":"req","op":"map-service","name":"api","code":"SECRET_CODE","message":"nope"}`,
		`{"v":7,"event":"service-failed","requestId":"req","op":"map-service","name":"api","code":"INTERNAL","message":"dial tcSecretAddressMaterial123456789 failed"}`,
	}
	for _, line := range invalid {
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatalf("accepted malformed service event: %s", line)
		}
	}
}

func TestMobileExposeProtocolContract(t *testing.T) {
	if !slices.Contains(Capabilities, "mobile-expose-v1") {
		t.Fatalf("Capabilities missing mobile-expose-v1: %v", Capabilities)
	}
	dir, wideDir := t.TempDir(), t.TempDir()
	_ = os.Chmod(dir, 0700)
	_ = os.Chmod(wideDir, 0755)
	sockStr := "unix:" + filepath.Join(dir, "mobile.sock")
	sockJSON, _ := json.Marshal(sockStr)
	wideJSON, _ := json.Marshal("unix:" + filepath.Join(wideDir, "mobile.sock"))

	cmd, err := ParseCommand([]byte(`{"v":7,"op":"mobile-expose","requestId":"m1","port":7449,"target":` + string(sockJSON) + `}`))
	if err != nil || cmd.Op != "mobile-expose" || cmd.RequestID != "m1" || cmd.Port != 7449 || cmd.Target != sockStr {
		t.Fatalf("mobile-expose parse = %+v, %v", cmd, err)
	}
	cmd, err = ParseCommand([]byte(`{"v":7,"op":"mobile-unexpose","requestId":"m2","port":7449}`))
	if err != nil || cmd.Op != "mobile-unexpose" || cmd.RequestID != "m2" || cmd.Port != 7449 {
		t.Fatalf("mobile-unexpose parse = %+v, %v", cmd, err)
	}
	for _, line := range []string{
		`{"v":7,"op":"mobile-expose","port":7449,"target":` + string(sockJSON) + `}`,
		`{"v":7,"op":"mobile-expose","requestId":"","port":7449,"target":` + string(sockJSON) + `}`,
		`{"v":7,"op":"mobile-expose","requestId":"r","port":1023,"target":` + string(sockJSON) + `}`,
		`{"v":7,"op":"mobile-expose","requestId":"r","port":65536,"target":` + string(sockJSON) + `}`,
		`{"v":7,"op":"mobile-expose","requestId":"r","port":7449,"target":"tcp:127.0.0.1:8080"}`,
		`{"v":7,"op":"mobile-expose","requestId":"r","port":7449,"target":"unix:relative.sock"}`,
		`{"v":7,"op":"mobile-expose","requestId":"r","port":7449,"target":` + string(wideJSON) + `}`,
		`{"v":7,"op":"mobile-expose","requestId":"r","port":7449,"target":` + string(sockJSON) + `,"extra":1}`,
		`{"v":7,"op":"mobile-unexpose","port":7449}`,
		`{"v":7,"op":"mobile-unexpose","requestId":"r","port":80}`,
		`{"v":7,"op":"mobile-unexpose","requestId":"r","port":7449,"extra":1}`,
	} {
		if _, err := ParseCommand([]byte(line)); err == nil || !IsProtocolError(err) {
			t.Fatalf("accepted invalid mobile command %s: %v", line, err)
		}
	}
	e1 := MobileExposed(7449, sockStr)
	e1.RequestID = "m1"
	b1, _ := json.Marshal(e1)
	if p1, err := ParseEvent(b1); err != nil || p1.Port != 7449 || p1.ProxyProtocol == nil || *p1.ProxyProtocol != "v2" {
		t.Fatalf("ParseEvent(mobile-exposed) = %+v, %v", p1, err)
	}
	e2 := MobileUnexposed(7449)
	e2.RequestID = "m2"
	b2, _ := json.Marshal(e2)
	if p2, err := ParseEvent(b2); err != nil || p2.Port != 7449 || p2.RequestID != "m2" {
		t.Fatalf("ParseEvent(mobile-unexposed) = %+v, %v", p2, err)
	}
	for _, line := range []string{
		`{"v":7,"event":"mobile-exposed","port":7449,"target":"unix:/run/mobe/mobile.sock","proxyProtocol":"v2"}`,
		`{"v":7,"event":"mobile-exposed","requestId":"r","port":7449,"target":"tcp:127.0.0.1:8080","proxyProtocol":"v2"}`,
		`{"v":7,"event":"mobile-exposed","requestId":"r","port":7449,"target":"unix:/run/mobe/mobile.sock","proxyProtocol":""}`,
		`{"v":7,"event":"mobile-exposed","requestId":"r","port":7449,"target":"unix:/run/mobe/mobile.sock","proxyProtocol":"v2","admission":"any"}`,
		`{"v":7,"event":"mobile-unexposed","port":7449}`,
		`{"v":7,"event":"mobile-unexposed","requestId":"r","port":80}`,
	} {
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatalf("accepted invalid mobile event: %s", line)
		}
	}
}

type deviceIDSampleFile struct {
	MaxLength int              `json:"maxLength"`
	Pattern   string           `json:"pattern"`
	Samples   []deviceIDSample `json:"samples"`
}

type deviceIDSample struct {
	ID    string `json:"id"`
	Valid bool   `json:"valid"`
	Label string `json:"label"`
}

func loadDeviceIDSamples(t *testing.T) deviceIDSampleFile {
	t.Helper()
	path := filepath.Join("..", "..", "..", "..", "contract", "service-connect", "device-id-samples.json")
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read shared device-id samples %s: %v", path, err)
	}
	var file deviceIDSampleFile
	if err := json.Unmarshal(data, &file); err != nil {
		t.Fatalf("unmarshal shared device-id samples: %v", err)
	}
	if len(file.Samples) == 0 {
		t.Fatal("shared device-id samples file has no samples")
	}
	return file
}

func TestServiceDeviceIDCrossLanguageSamples(t *testing.T) {
	samples := loadDeviceIDSamples(t)
	for _, sample := range samples.Samples {
		idJSON, err := json.Marshal(sample.ID)
		if err != nil {
			t.Fatalf("marshal %s: %v", sample.Label, err)
		}
		cmdLine := `{"v":7,"op":"map-service","requestId":"req-map","name":"api","deviceId":` + string(idJSON) + `,"address":"tcPlaceholderAddressNotASecret","serverPublic":"nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","remotePort":8080,"recordGeneration":7,"localPort":0}`
		cmd, cmdErr := ParseCommand([]byte(cmdLine))
		if sample.Valid {
			if cmdErr != nil {
				t.Errorf("map-service rejected valid deviceId %s (%q): %v", sample.Label, sample.ID, cmdErr)
			} else if cmd.DeviceID != sample.ID {
				t.Errorf("map-service deviceId = %q, want %q", cmd.DeviceID, sample.ID)
			}
		} else if cmdErr == nil || !IsProtocolError(cmdErr) {
			t.Errorf("map-service accepted invalid deviceId %s (%q): %v", sample.Label, sample.ID, cmdErr)
		}

		eventLine := `{"v":7,"event":"service-mapped","requestId":"req-map","service":{"name":"api","deviceId":` + string(idJSON) + `,"remotePort":8080,"recordGeneration":1,"localPort":18080,"activeConnections":0,"path":"unknown","pathDetail":null,"observedAtMs":null,"lastDialState":"unknown","lastDialMs":null,"lastError":null,"lastErrorAtMs":null}}`
		ev, evErr := ParseEvent([]byte(eventLine))
		if sample.Valid {
			if evErr != nil {
				t.Errorf("service-mapped rejected valid deviceId %s (%q): %v", sample.Label, sample.ID, evErr)
			} else if ev.Service == nil || ev.Service.DeviceID != sample.ID {
				t.Errorf("service-mapped deviceId mismatch for %s", sample.Label)
			}
		} else if evErr == nil || !IsProtocolError(evErr) {
			t.Errorf("service-mapped accepted invalid deviceId %s (%q): %v", sample.Label, sample.ID, evErr)
		}
	}

	minted := `"d.0123456789abcdef0123456789abcdef"`
	for _, badName := range []string{"svc.dot", "API", "svc:colon", ".svc", ""} {
		nameJSON, _ := json.Marshal(badName)
		cmdLine := `{"v":7,"op":"map-service","requestId":"req-map","name":` + string(nameJSON) + `,"deviceId":` + minted + `,"address":"tcPlaceholderAddressNotASecret","serverPublic":"nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","remotePort":8080,"recordGeneration":7,"localPort":0}`
		if _, err := ParseCommand([]byte(cmdLine)); err == nil || !IsProtocolError(err) {
			t.Errorf("map-service accepted invalid service name %q: %v", badName, err)
		}
		evLine := `{"v":7,"event":"service-mapped","requestId":"req-map","service":{"name":` + string(nameJSON) + `,"deviceId":` + minted + `,"remotePort":8080,"recordGeneration":1,"localPort":18080,"activeConnections":0,"path":"unknown","pathDetail":null,"observedAtMs":null,"lastDialState":"unknown","lastDialMs":null,"lastError":null,"lastErrorAtMs":null}}`
		if _, err := ParseEvent([]byte(evLine)); err == nil || !IsProtocolError(err) {
			t.Errorf("service-mapped accepted invalid service name %q: %v", badName, err)
		}
	}
}

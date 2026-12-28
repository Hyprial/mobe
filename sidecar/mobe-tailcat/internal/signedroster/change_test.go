package signedroster

import (
	"encoding/json"
	"os"
	"testing"
)

func TestSharedSignerChanges(t *testing.T) {
	data, err := os.ReadFile("../../../../contract/fixtures/signed-roster/signer-changes.json")
	if err != nil {
		t.Fatal(err)
	}
	type example struct {
		Name  string `json:"name"`
		Chain []struct {
			Raw       string `json:"raw"`
			Signature []byte `json:"signature"`
		} `json:"chain"`
	}
	var file struct {
		Org      string            `json:"org"`
		Keys     map[string]string `json:"keys"`
		Accepted []example         `json:"accepted"`
		Refused  []example         `json:"refused"`
	}
	if err := json.Unmarshal(data, &file); err != nil {
		t.Fatal(err)
	}
	if len(file.Accepted) != 6 || len(file.Refused) != 28 {
		t.Fatalf("shared file has %d accepted and %d refused chains", len(file.Accepted), len(file.Refused))
	}
	verify := func(e example) ([]Change, error) {
		chain := []Signed{}
		for _, c := range e.Chain {
			chain = append(chain, Signed{Raw: []byte(c.Raw), Signature: c.Signature})
		}
		return VerifyChanges(chain, file.Org)
	}
	for _, e := range file.Accepted {
		if got, err := verify(e); err != nil || len(got) != len(e.Chain) {
			t.Errorf("%s: %v", e.Name, err)
		}
	}
	for _, e := range file.Refused {
		if _, err := verify(e); err == nil {
			t.Errorf("%s: accepted", e.Name)
		}
	}
	got, _ := verify(file.Accepted[2])
	if len(got) != 2 || got[0] != (Change{file.Keys["owner-1"], file.Keys["owner-2"], ""}) || got[1] != (Change{file.Keys["owner-2"], file.Keys["owner-3"], ""}) {
		t.Errorf("two changes: %v", got)
	}
	got, _ = verify(file.Accepted[5])
	chain, confirmed := Split(got)
	if len(chain) != 2 || len(confirmed) != 2 || confirmed[1] != (Change{file.Keys["owner-3"], file.Keys["device-c"], "c"}) {
		t.Errorf("two changes and two confirmed devices: %v, %v", chain, confirmed)
	}
}

package signedroster

import (
	"encoding/json"
	"os"
	"testing"
)

func TestSharedNextNumbers(t *testing.T) {
	data, err := os.ReadFile("../../../../contract/fixtures/signed-roster/next.json")
	if err != nil {
		t.Fatal(err)
	}
	var next struct {
		Cases []struct {
			After *string  `json:"after"`
			State string   `json:"state"`
			Admit bool     `json:"admit"`
			Next  []uint64 `json:"next"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(data, &next); err != nil {
		t.Fatal(err)
	}
	if len(next.Cases) != 18 {
		t.Fatalf("shared file has %d cases", len(next.Cases))
	}
	file := shared(t)
	for i, item := range next.Cases {
		list, device := NewList(file.Org), "new"
		if item.After != nil {
			list, _ = list.Merge(file.signed(*item.After), file.Trusted)
			device = file.Rows[*item.After].Row.Device
			if len(list.Rows()) != 1 {
				t.Fatalf("case %d: no row %q", i, *item.After)
			}
		}
		numbers := func() (uint64, uint64, error) { return list.NextRemoval(device, item.State) }
		if item.Admit {
			numbers = func() (uint64, uint64, error) { return list.NextJoin(device) }
		} else if item.State == StateActive {
			numbers = func() (uint64, uint64, error) { return list.NextChange(device) }
		}
		join, n, err := numbers()
		if item.Next == nil {
			if err == nil {
				t.Errorf("case %d: got %d, %d, want a refusal", i, join, n)
			}
			continue
		}
		if err != nil || join != item.Next[0] || n != item.Next[1] {
			t.Errorf("case %d: got %d, %d, %v, want %v", i, join, n, err, item.Next)
		}
	}
}

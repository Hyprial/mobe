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

func TestSharedPairs(t *testing.T) {
	data, err := os.ReadFile("../../../../contract/fixtures/signed-roster/pair.json")
	if err != nil {
		t.Fatal(err)
	}
	var pairs struct {
		Cases []struct {
			Rows     []string `json:"rows"`
			Space    string   `json:"space"`
			Revision string   `json:"revision"`
			Number   uint64   `json:"number"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(data, &pairs); err != nil {
		t.Fatal(err)
	}
	if len(pairs.Cases) != 8 {
		t.Fatalf("shared file has %d cases", len(pairs.Cases))
	}
	file := shared(t)
	for i, item := range pairs.Cases {
		list, _ := NewList(file.Org).Merge(file.signed(append(item.Rows, "removed-without-earlier-row")...), file.Trusted)
		var peers []Peer
		for _, name := range item.Rows {
			row := file.Rows[name].Row
			peers = append(peers, Peer{Device: row.Device, MasterPublic: *row.MasterPublic, ServerPublic: *row.ServerPublic})
		}
		for _, order := range [][2]Peer{{peers[0], peers[1]}, {peers[1], peers[0]}} {
			revision, number, ok := list.Pair(item.Space, order[0], order[1])
			if revision != item.Revision || number != item.Number || ok != (item.Revision != "") {
				t.Errorf("case %d: got %q, %d, %v", i, revision, number, ok)
			}
		}
	}
}

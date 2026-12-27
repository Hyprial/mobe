package signedroster

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"os"
	"reflect"
	"slices"
	"testing"
)

type sharedFile struct {
	Purpose    string            `json:"purpose"`
	SeedPrefix string            `json:"seedPrefix"`
	Keys       map[string]string `json:"keys"`
	Org        string            `json:"org"`
	Trusted    []string          `json:"trusted"`
	Rows       map[string]struct {
		Row       Fields `json:"row"`
		Raw       string `json:"raw"`
		Signature []byte `json:"signature"`
	} `json:"rows"`
	Refused []struct {
		Name      string `json:"name"`
		Reason    string `json:"reason"`
		Raw       []byte `json:"rawBase64"`
		Signature []byte `json:"signature"`
	} `json:"refused"`
	Merges []struct {
		Name   string   `json:"name"`
		Rows   []string `json:"rows"`
		Result []string `json:"result"`
	} `json:"merges"`
}

func shared(t *testing.T) sharedFile {
	t.Helper()
	data, err := os.ReadFile("../../../../contract/fixtures/signed-roster/rows.json")
	if err != nil {
		t.Fatal(err)
	}
	var file sharedFile
	if err := json.Unmarshal(data, &file); err != nil {
		t.Fatal(err)
	}
	if len(file.Rows) != 14 || len(file.Refused) != 45 || len(file.Merges) != 11 {
		t.Fatalf("shared file has %d rows, %d refused, %d merges", len(file.Rows), len(file.Refused), len(file.Merges))
	}
	return file
}

func (f sharedFile) signed(names ...string) []Signed {
	out := make([]Signed, 0, len(names))
	for _, name := range names {
		out = append(out, Signed{Raw: []byte(f.Rows[name].Raw), Signature: f.Rows[name].Signature})
	}
	return out
}

func testKey(label string) ed25519.PrivateKey {
	seed := sha256.Sum256([]byte("mobe-signed-roster-test/" + label))
	return ed25519.NewKeyFromSeed(seed[:])
}

func testPublic(label string) string {
	return base64.StdEncoding.EncodeToString(testKey(label).Public().(ed25519.PublicKey))
}

func permutations(rows []Signed) [][]Signed {
	if len(rows) < 2 {
		return [][]Signed{slices.Clone(rows)}
	}
	var out [][]Signed
	for i := range rows {
		for _, tail := range permutations(slices.Concat(rows[:i], rows[i+1:])) {
			out = append(out, append([]Signed{rows[i]}, tail...))
		}
	}
	return out
}

func TestSharedRowsAreAcceptedWithTheirContent(t *testing.T) {
	file := shared(t)
	if file.Purpose+"\x00" != purpose || file.SeedPrefix != "mobe-signed-roster-test/" {
		t.Fatal("shared constants differ")
	}
	labels := map[string]string{}
	for label, public := range file.Keys {
		labels[public] = label
		if testPublic(label) != public {
			t.Errorf("key %s differs", label)
		}
	}
	for name, item := range file.Rows {
		received := file.signed(name)[0]
		row, err := Verify(received, file.Trusted, file.Org)
		if err != nil {
			t.Errorf("%s: %v", name, err)
			continue
		}
		if !reflect.DeepEqual(row.Fields(), item.Row) {
			t.Errorf("%s: got %+v, want %+v", name, row.Fields(), item.Row)
		}
		if !reflect.DeepEqual(row.Signed(), received) {
			t.Errorf("%s: the received bytes changed", name)
		}
		if again := signRaw(labels[item.Row.Signer], received.Raw); !reflect.DeepEqual(again, received) {
			t.Errorf("%s: another signature", name)
		}
	}
}

func TestSharedRefusedRowsAreRefusedAlone(t *testing.T) {
	file := shared(t)
	reasons := map[string]error{"invalid": ErrInvalid, "org": ErrOrg, "signer": ErrSigner, "signature": ErrSignature}
	received := file.signed("first")
	for _, item := range file.Refused {
		received = append(received, Signed{Raw: item.Raw, Signature: item.Signature})
	}
	received = append(received, file.signed("member-without-account")...)
	list, refused := NewList(file.Org).Merge(received, file.Trusted)
	for i, item := range file.Refused {
		if want := reasons[item.Reason]; want == nil || refused[i+1] != want {
			t.Errorf("%s: got %v, want %v", item.Name, refused[i+1], want)
		}
	}
	if refused[0] != nil || refused[len(refused)-1] != nil {
		t.Errorf("valid rows were refused: %v, %v", refused[0], refused[len(refused)-1])
	}
	if want := file.signed("first", "member-without-account"); !reflect.DeepEqual(list.Rows(), want) {
		t.Errorf("list has %d rows, want the 2 valid ones", len(list.Rows()))
	}
}

func TestSharedMergesDoNotDependOnOrderGroupingOrRepeats(t *testing.T) {
	file := shared(t)
	for _, item := range file.Merges {
		want := file.signed(item.Result...)
		for _, order := range permutations(file.signed(item.Rows...)) {
			list := NewList(file.Org)
			for _, record := range slices.Concat(order, order) {
				list, _ = list.Merge([]Signed{record}, file.Trusted)
			}
			if !reflect.DeepEqual(list.Rows(), want) {
				t.Errorf("%s: another result for one order", item.Name)
			}
			for split := range order {
				left, _ := NewList(file.Org).Merge(order[:split], file.Trusted)
				right, _ := NewList(file.Org).Merge(order[split:], file.Trusted)
				joined, _ := left.Merge(right.Rows(), file.Trusted)
				if !reflect.DeepEqual(joined.Rows(), want) {
					t.Errorf("%s: another result for one grouping", item.Name)
				}
			}
		}
	}
}

func TestRowSizeIsLimited(t *testing.T) {
	raw := []byte(shared(t).Rows["first"].Raw)
	for len(raw) < MaxRow {
		raw = append(raw, ' ')
	}
	if _, err := Decode(raw); err != nil {
		t.Errorf("the largest row: %v", err)
	}
	if _, err := Decode(append(raw, ' ')); err != ErrInvalid {
		t.Errorf("one byte more: %v", err)
	}
}

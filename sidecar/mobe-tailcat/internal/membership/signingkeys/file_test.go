// The file must match what a restart reads, also when a write reports an error
// although the new content is already in place.
package signingkeys

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
)

func TestFailedWriteIsRepeatedBeforeSuccess(t *testing.T) {
	for _, replaced := range []bool{false, true} {
		dir := filepath.Join(t.TempDir(), "keys")
		if err := os.Mkdir(dir, 0700); err != nil {
			t.Fatal(err)
		}
		path := filepath.Join(dir, "file")
		f := load(t, path)
		first, second := sampleKey(1), sampleKey(2)
		if err := put(f, first); err != nil {
			t.Fatal(err)
		}
		f.write = func(path string, data []byte) error {
			if replaced {
				if err := privatefs.Write(path, data); err != nil {
					t.Fatal(err)
				}
			}
			return errors.New("injected")
		}
		if err := put(f, second); err != ErrWrite {
			t.Fatal(err)
		}
		if err := put(f, first); err != ErrWrite {
			t.Errorf("replaced %t: success while the file is uncertain: %v", replaced, err)
		}
		f.write = privatefs.Write
		if err := put(f, first); err != nil {
			t.Fatal(err)
		}
		if got := get(load(t, path)); got != first {
			t.Errorf("replaced %t: a restart shows %v, want %v", replaced, got, first)
		}
	}
}

func sampleKey(b byte) Key {
	raw := []byte(strings.Repeat(string(rune(b)), 32))
	return Key{DeviceUID: strings.Repeat("a", 32), PublicKey: base64.StdEncoding.EncodeToString(raw)}
}

func TestAnswerForAForgottenNetworkIsDropped(t *testing.T) {
	var s Schedule
	key, before := sampleKey(1), s.Current("root")
	s.Forget("root")
	after := s.Current("root")
	s.Done("root", before, "a", key, Accepted)
	s.RefusesKeys("root", before, "a")
	if !s.Due("root", "a", key) || s.KeysRefused("root", "a") {
		t.Fatal("an answer for the old network changed the new one")
	}
	s.Done("root", after, "a", key, Accepted)
	s.RefusesKeys("root", after, "a")
	if s.Due("root", "a", key) || !s.KeysRefused("root", "a") {
		t.Fatal("an answer for the current network was dropped")
	}
}

func bob(string, string) (Member, bool) { return Member{"bob", "master", "server"}, true }

func load(t *testing.T, path string) *File {
	t.Helper()
	f, err := Load(path, json.Unmarshal)
	if err != nil {
		t.Fatal(err)
	}
	return f
}

func put(f *File, key Key) error { return f.Put("root", "b", key, bob) }

func get(f *File) Key { key, _ := f.Get("root", "b", bob); return key }

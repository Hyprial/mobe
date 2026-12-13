// Unsupported platforms reject diagnostic writes explicitly instead of opening
// a path without the descriptor guarantees of the supported Unix implementation.

//go:build !android && !darwin && !ios && !linux

package diagnostic

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

func TestAppendFileUnsupported(t *testing.T) {
	path := filepath.Join(t.TempDir(), "unsupported.jsonl")
	if err := AppendFile(path, []byte(`{"stage":"unsupported"}`)); !errors.Is(err, ErrUnsupported) {
		t.Fatalf("unsupported append error=%v", err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("unsupported append created a file: %v", err)
	}
}

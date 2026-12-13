// Supported Unix diagnostic file tests prove descriptor-based type checks,
// private modes, no-follow behavior, nonblocking FIFO rejection and JSONL append
// serialization without touching rejected caller files.

//go:build android || darwin || ios || linux

package diagnostic

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

func TestAppendFileNewAndExistingPermissions(t *testing.T) {
	directory := t.TempDir()
	newPath := filepath.Join(directory, "new.jsonl")
	if err := AppendFile(newPath, []byte(`{"stage":"new"}`)); err != nil {
		t.Fatal(err)
	}
	assertPrivateJSONL(t, newPath, `{"stage":"new"}`+"\n")

	existingPath := filepath.Join(directory, "existing.jsonl")
	if err := os.WriteFile(existingPath, []byte("prefix\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(existingPath, 0o644); err != nil {
		t.Fatal(err)
	}
	if err := AppendFile(existingPath, []byte(`{"stage":"existing"}`)); err != nil {
		t.Fatal(err)
	}
	assertPrivateJSONL(t, existingPath, "prefix\n"+`{"stage":"existing"}`+"\n")

	stickyPath := filepath.Join(directory, "sticky.jsonl")
	if err := os.WriteFile(stickyPath, []byte("prefix\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := unix.Chmod(stickyPath, 0o1600); err != nil {
		t.Fatal(err)
	}
	if err := AppendFile(stickyPath, []byte(`{"stage":"sticky"}`)); err != nil {
		t.Fatal(err)
	}
	assertPrivateJSONL(t, stickyPath, "prefix\n"+`{"stage":"sticky"}`+"\n")
}

func TestAppendFileRejectsNonRegularWithoutTouching(t *testing.T) {
	directory := t.TempDir()
	target := filepath.Join(directory, "target.jsonl")
	if err := os.WriteFile(target, []byte("unchanged\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(directory, "link.jsonl")
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
	if err := AppendFile(link, []byte(`{"stage":"link"}`)); err == nil {
		t.Fatal("symlink append succeeded")
	}
	content, err := os.ReadFile(target)
	if err != nil || string(content) != "unchanged\n" {
		t.Fatalf("symlink target changed: content=%q err=%v", content, err)
	}
	info, err := os.Stat(target)
	if err != nil || info.Mode().Perm() != 0o644 {
		t.Fatalf("symlink target mode changed: mode=%v err=%v", info.Mode().Perm(), err)
	}
	if info, err := os.Lstat(link); err != nil || info.Mode()&os.ModeSymlink == 0 {
		t.Fatalf("symlink replaced: mode=%v err=%v", info.Mode(), err)
	}
	if err := AppendFile(directory, []byte(`{"stage":"directory"}`)); err == nil {
		t.Fatal("directory append succeeded")
	}

	fifo := filepath.Join(directory, "fifo")
	if err := unix.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	result := make(chan error, 1)
	go func() { result <- AppendFile(fifo, []byte(`{"stage":"fifo"}`)) }()
	select {
	case err := <-result:
		if err == nil {
			t.Fatal("FIFO append succeeded")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("FIFO rejection blocked")
	}
}

func TestAppendFileConcurrentRecords(t *testing.T) {
	path := filepath.Join(t.TempDir(), "concurrent.jsonl")
	const count = 16
	var wait sync.WaitGroup
	errors := make(chan error, count)
	for index := range count {
		wait.Add(1)
		go func() {
			defer wait.Done()
			if err := AppendFile(path, fmt.Appendf(nil, `{"index":%d}`, index)); err != nil {
				errors <- err
			}
		}()
	}
	wait.Wait()
	close(errors)
	for err := range errors {
		t.Error(err)
	}
	content, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSuffix(string(content), "\n"), "\n")
	if len(lines) != count {
		t.Fatalf("JSONL line count=%d content=%q", len(lines), content)
	}
	seen := make(map[int]bool, count)
	for _, line := range lines {
		var record struct {
			Index int `json:"index"`
		}
		if err := json.Unmarshal([]byte(line), &record); err != nil {
			t.Fatalf("interleaved JSONL record %q: %v", line, err)
		}
		seen[record.Index] = true
	}
	if len(seen) != count {
		t.Fatalf("unique records=%d", len(seen))
	}
}

func TestAppendFileRejectsMultilineRecord(t *testing.T) {
	path := filepath.Join(t.TempDir(), "multiline.jsonl")
	if err := AppendFile(path, []byte("first\nsecond")); err == nil {
		t.Fatal("multiline record succeeded")
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("rejected record created a file: %v", err)
	}
}

func TestAppendFileFailedWriteLeavesCallerFileUntouched(t *testing.T) {
	directory := t.TempDir()
	path := filepath.Join(directory, "limited.jsonl")
	prefix := `{"stage":"prefix"}` + "\n"
	if err := os.WriteFile(path, []byte(prefix), 0o666); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0o666); err != nil {
		t.Fatal(err)
	}
	if err := unix.Chmod(path, 0o1666); err != nil {
		t.Fatal(err)
	}
	var limit unix.Rlimit
	if err := unix.Getrlimit(unix.RLIMIT_FSIZE, &limit); err != nil {
		t.Fatal(err)
	}
	record := `{"stage":"` + strings.Repeat("x", 4096) + `"}`
	for _, extraBytes := range []uint64{128, 0} {
		restricted := unix.Rlimit{Cur: uint64(len(prefix)) + extraBytes, Max: limit.Max}
		if unix.Setrlimit(unix.RLIMIT_FSIZE, &restricted) != nil {
			t.Fatalf("failed write regression cannot apply RLIMIT_FSIZE extra=%d", extraBytes)
		}
		if err := AppendFile(path, []byte(record)); err == nil {
			unix.Setrlimit(unix.RLIMIT_FSIZE, &limit)
			t.Fatalf("file-size limit extra=%d did not fire; this test proves nothing about a failed append", extraBytes)
		}
		if err := unix.Setrlimit(unix.RLIMIT_FSIZE, &limit); err != nil {
			t.Fatal(err)
		}
		info, err := os.Lstat(path)
		if err != nil {
			t.Fatal(err)
		}
		if mode := info.Mode(); mode.Perm() != 0o666 || mode&os.ModeSticky == 0 {
			t.Fatalf("failed append extra=%d changed caller mode: %v", extraBytes, mode)
		}
		content, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		if string(content) != prefix {
			t.Fatalf("failed append extra=%d left a torn line: content=%q", extraBytes, content)
		}
	}
	if err := AppendFile(path, []byte(`{"stage":"after"}`)); err != nil {
		t.Fatal(err)
	}
	assertPrivateJSONL(t, path, prefix+`{"stage":"after"}`+"\n")
}

func assertPrivateJSONL(t *testing.T, path, expected string) {
	t.Helper()
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if !info.Mode().IsRegular() || info.Mode().Perm() != 0o600 || info.Mode()&(os.ModeSticky|os.ModeSetuid|os.ModeSetgid) != 0 {
		t.Fatalf("file mode=%v", info.Mode())
	}
	content, err := os.ReadFile(path)
	if err != nil || string(content) != expected {
		t.Fatalf("file content=%q err=%v", content, err)
	}
}

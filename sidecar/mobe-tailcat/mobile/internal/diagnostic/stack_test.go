// Stack sanitizer tests include live runtime evidence in the parent mobile
// package and deterministic multiline, malformed and identity cases here.
package diagnostic

import (
	"fmt"
	"runtime"
	"strings"
	"testing"
)

func TestSanitizeStackRemovesArgumentsAndPreservesFrames(t *testing.T) {
	created := "created by example.com/mod.start in goroutine 7"
	raw := strings.Join([]string{
		"goroutine 42 [IO wait]:",
		"example.com/mod.hold(",
		"\t0x1111111111111111,",
		"\t0x5eed5eed5eed5eed)",
		"\texample.com/mod/hold.go:12 +0x20",
		"example.com/mod.(*Engine).Run()",
		"\texample.com/mod/run.go:30 +0x10",
		created,
		"\texample.com/mod/start.go:40 +0x30",
		"",
	}, "\n")
	sanitized, err := SanitizeStack(raw)
	if err != nil {
		t.Fatal(err)
	}
	for _, word := range []string{"0x1111111111111111", "0x5eed5eed5eed5eed"} {
		if strings.Contains(sanitized, word) {
			t.Fatalf("argument word %s remains", word)
		}
	}
	for _, required := range []string{"goroutine 42 [IO wait]:", "example.com/mod.hold()", "example.com/mod.(*Engine).Run()", "example.com/mod/hold.go:12 +0x20", created, "example.com/mod/start.go:40 +0x30"} {
		if !strings.Contains(sanitized, required) {
			t.Fatalf("required frame text %q missing from\n%s", required, sanitized)
		}
	}
}

func TestSanitizeStackAcceptsElisionLines(t *testing.T) {
	frame := func(index int) string {
		return fmt.Sprintf("example.com/mod.level%d(0x%x)\n\texample.com/mod/levels.go:%d +0x10", index, 0x1000+index, index+1)
	}
	for _, elision := range []string{"...12 frames elided...", "...additional frames elided..."} {
		lines := []string{"goroutine 7 [running]:"}
		for index := 0; index < 2; index++ {
			lines = append(lines, frame(index))
		}
		lines = append(lines, elision, frame(2), "created by example.com/mod.start in goroutine 1", "\texample.com/mod/start.go:9 +0x20", "")
		raw := strings.Join(lines, "\n")
		sanitized, err := SanitizeStack(raw)
		if err != nil {
			t.Fatalf("elision line %q rejected: %v", elision, err)
		}
		for _, expected := range []string{elision, "example.com/mod.level0()", "example.com/mod.level2()", "created by example.com/mod.start in goroutine 1"} {
			if !strings.Contains(sanitized, expected) {
				t.Fatalf("elided stack lost %q in\n%s", expected, sanitized)
			}
		}
		if strings.Contains(sanitized, "0x100") {
			t.Fatalf("elided stack kept argument words in\n%s", sanitized)
		}
	}
	for _, raw := range []string{
		"...12 frames elided...",
		"goroutine 7 [running]:\n...12 frames elided...",
		"goroutine 7 [running]:\nmain.level(0x1)\n\tmain/level.go:1 +0x1\n... frames elided...",
	} {
		if sanitized, err := SanitizeStack(raw); err == nil || sanitized != "" {
			t.Fatalf("malformed elision accepted: sanitized=%q err=%v input=%q", sanitized, err, raw)
		}
	}
}

func TestSanitizeStackPreservesInlineMarkerAndRejectsInventedMarker(t *testing.T) {
	raw := strings.Join([]string{
		"goroutine 5 [running]:",
		"example.com/mod.outer(...)",
		"\texample.com/mod/outer.go:10",
		"example.com/mod.inner(...)",
		"\texample.com/mod/inner.go:20",
		"example.com/mod.real({0x4008000000000000, 0x1})",
		"\texample.com/mod/real.go:30 +0x18",
		"",
	}, "\n")
	sanitized, err := SanitizeStack(raw)
	if err != nil {
		t.Fatal(err)
	}
	for _, expected := range []string{"example.com/mod.outer(...)", "example.com/mod.inner(...)", "example.com/mod.real()"} {
		if !strings.Contains(sanitized, expected) {
			t.Fatalf("inline stack lost %q in\n%s", expected, sanitized)
		}
	}
	if strings.Contains(sanitized, "0x4008000000000000") {
		t.Fatalf("inline stack kept argument words in\n%s", sanitized)
	}
	for _, raw := range []string{
		"goroutine 5 [running]:\nmain.outer(...)\nmain.inner(...)",
		"goroutine 5 [running]:\nmain.outer(...)\n...3 frames elided...",
		"goroutine 5 [running]:\nmain.outer(...)",
		"goroutine 5 [running]:\nmain.a(0x1)\nmain.b(0x2)\n\tmain/b.go:2 +0x2",
		"goroutine 5 [running]:\nmain.a(0x1)\n\tmain/a.go:1 +0x1\nmain.b(0x2)",
		"goroutine 5 [running]:\nmain.a(0x1)\n\tmain/a.go:1 +0x1\nmain.b(0x2)\n\ngoroutine 6 [running]:\nmain.c(0x3)\n\tmain/c.go:3 +0x3",
	} {
		if sanitized, err := SanitizeStack(raw); err == nil || sanitized != "" {
			t.Fatalf("frame without its own source line accepted: sanitized=%q err=%v input=%q", sanitized, err, raw)
		}
	}
	for _, raw := range []string{
		"goroutine 5 [running]:\nmain.outer(0x1, ...)\n\tmain/outer.go:1 +0x1",
		"goroutine 5 [running]:\nmain.outer(..., 0x1)\n\tmain/outer.go:1 +0x1",
		"goroutine 5 [running]:\nmain.outer(..., ...)\n\tmain/outer.go:1 +0x1",
	} {
		sanitized, err := SanitizeStack(raw)
		if err != nil || sanitized != "goroutine 5 [running]:\nmain.outer()\n\tmain/outer.go:1 +0x1" {
			t.Fatalf("argument-list ellipsis frame not de-argumented: sanitized=%q err=%v input=%q", sanitized, err, raw)
		}
	}
}

//go:noinline
func descendToStackCapture(depth int) string {
	if depth > 0 {
		return descendToStackCapture(depth - 1)
	}
	buffer := make([]byte, 8<<20)
	return string(buffer[:runtime.Stack(buffer, true)])
}

func TestSanitizeStackAcceptsLiveRuntimeStacks(t *testing.T) {
	for _, depth := range []int{3, 99, 140} {
		raw := descendToStackCapture(depth)
		sanitized, err := SanitizeStack(raw)
		if err != nil {
			t.Fatalf("live runtime stack at depth %d rejected: %v", depth, err)
		}
		elided := strings.Count(raw, " frames elided...")
		if (depth >= 99) != (elided > 0) {
			t.Fatalf("depth %d positive control changed: elision lines=%d", depth, elided)
		}
		if elided > 0 && strings.Count(sanitized, " frames elided...") != elided {
			t.Fatalf("depth %d dropped an elision line", depth)
		}
		for _, block := range strings.Split(sanitized, "\n\n") {
			header := strings.SplitN(block, "\n", 2)[0]
			if !strings.HasPrefix(header, "goroutine ") || strings.Count(block, "\n\t") == 0 {
				t.Fatalf("depth %d lost a live goroutine block: %q", depth, block)
			}
		}
		for _, line := range strings.Split(sanitized, "\n") {
			if line == "" || strings.HasPrefix(line, "\t") || strings.HasPrefix(line, "goroutine ") || strings.HasPrefix(line, "created by ") || strings.HasPrefix(line, "...") || strings.HasSuffix(line, "()") || strings.HasSuffix(line, "(...)") {
				continue
			}
			t.Fatalf("depth %d kept an argument list: %q", depth, line)
		}
	}
}

func TestSanitizeStackRejectsMalformedInput(t *testing.T) {
	for _, raw := range []string{
		"",
		"not a goroutine stack",
		"goroutine 1 [running]:\n",
		"goroutine 1 [running]:\nmain.hold(\n\t0x1",
		"goroutine 1 [running]:\nmain.hold(0x1) trailing\n\tmain/hold.go:1 +0x1\n",
		"goroutine 1 [running]:\nmain.hold(0x1)\n\tmain/hold.go:1 +0x1\n\ngoroutine 2 [running]:\n",
		"goroutine 1 [running]:\nmain.hold(0x1)\n\tmain/hold.go:1 +0x1\n\ngoroutine 2 [running]:\n\tmain/hold.go:2 +0x2\n",
	} {
		if sanitized, err := SanitizeStack(raw); err == nil || sanitized != "" {
			t.Fatalf("malformed input accepted: sanitized=%q err=%v input=%q", sanitized, err, raw)
		}
	}
}

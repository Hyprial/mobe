// Diagnostic stacks retain lifecycle structure while removing every call
// argument value. The parser handles receiver parentheses and multiline argument
// lists, preserves created-by headers, source locations and the runtime's own
// elision and inline markers, and rejects malformed or empty input rather than
// emitting a misleading partial record. The inline marker is kept only when it
// is the whole argument list; the runtime prints it for inlined and ancestor
// frames and never alongside argument values. Every function and created-by
// frame must be followed by its own source line, as the runtime always prints
// them in pairs.
package diagnostic

import (
	"errors"
	"fmt"
	"strconv"
	"strings"
)

const inlineMarker = "(...)"

func SanitizeStack(raw string) (string, error) {
	if raw == "" {
		return "", errors.New("empty goroutine stack")
	}
	lines := strings.Split(raw, "\n")
	output := make([]string, 0, len(lines))
	headers := 0
	blockFrames := 0
	awaitingSource := false
	for index := 0; index < len(lines); {
		line := lines[index]
		if awaitingSource {
			if !strings.HasPrefix(line, "\t") || strings.HasPrefix(line, "\t\t") || strings.TrimSpace(line) == "\t" {
				return "", fmt.Errorf("frame without its source line at line %d", index+1)
			}
			awaitingSource = false
			output = append(output, line)
			index++
			continue
		}
		switch {
		case line == "":
			output = append(output, line)
			index++
		case strings.HasPrefix(line, "goroutine "):
			if !validGoroutineHeader(line) || headers > 0 && blockFrames == 0 {
				return "", fmt.Errorf("malformed goroutine header at line %d", index+1)
			}
			headers++
			blockFrames = 0
			output = append(output, line)
			index++
		case isElisionLine(line):
			if blockFrames == 0 {
				return "", fmt.Errorf("elision marker without a frame at line %d", index+1)
			}
			output = append(output, line)
			index++
		case strings.HasPrefix(line, "created by "):
			if blockFrames == 0 {
				return "", fmt.Errorf("created-by frame without header at line %d", index+1)
			}
			blockFrames++
			output = append(output, line)
			awaitingSource = true
			index++
		case strings.HasPrefix(line, "\t"):
			return "", fmt.Errorf("source line without frame at line %d", index+1)
		case strings.HasPrefix(line, " "):
			return "", fmt.Errorf("unexpected indented stack line at line %d", index+1)
		default:
			if headers == 0 {
				return "", fmt.Errorf("function frame without header at line %d", index+1)
			}
			sanitized, consumed, err := sanitizeCall(lines, index)
			if err != nil {
				return "", err
			}
			blockFrames++
			output = append(output, sanitized)
			index += consumed
			awaitingSource = true
		}
	}
	if awaitingSource || headers == 0 || blockFrames == 0 {
		return "", errors.New("goroutine stack has no frames")
	}
	return strings.Join(output, "\n"), nil
}

func isElisionLine(line string) bool {
	if line == "...additional frames elided..." {
		return true
	}
	digits, found := strings.CutPrefix(line, "...")
	if !found {
		return false
	}
	digits, found = strings.CutSuffix(digits, " frames elided...")
	return found && digits != "" && strings.IndexFunc(digits, func(char rune) bool { return char < '0' || char > '9' }) < 0
}

func validGoroutineHeader(line string) bool {
	rest := strings.TrimPrefix(line, "goroutine ")
	identifier, state, found := strings.Cut(rest, " ")
	if !found {
		return false
	}
	if _, err := strconv.ParseUint(identifier, 10, 64); err != nil {
		return false
	}
	return strings.HasPrefix(state, "[") && strings.HasSuffix(state, "]:") && len(state) > 3
}

func sanitizeCall(lines []string, index int) (string, int, error) {
	line := lines[index]
	argumentStart := strings.LastIndex(line, "(")
	if argumentStart <= 0 {
		return "", 0, fmt.Errorf("function frame has no argument list at line %d", index+1)
	}
	depth, closeIndex, err := argumentDepth(line, argumentStart, 0)
	if err != nil || depth < 0 {
		return "", 0, fmt.Errorf("malformed argument list at line %d", index+1)
	}
	if depth == 0 {
		arguments := line[argumentStart : closeIndex+1]
		if arguments != inlineMarker && strings.TrimSpace(line[closeIndex+1:]) != "" {
			return "", 0, fmt.Errorf("unexpected argument suffix at line %d", index+1)
		}
		if arguments == inlineMarker {
			return line, 1, nil
		}
		return line[:argumentStart] + "()", 1, nil
	}
	for next := index + 1; next < len(lines); next++ {
		if strings.HasPrefix(lines[next], "goroutine ") {
			return "", 0, fmt.Errorf("unclosed argument list at line %d", index+1)
		}
		depth, closeIndex, err = argumentDepth(lines[next], 0, depth)
		if err != nil || depth < 0 {
			return "", 0, fmt.Errorf("malformed multiline arguments at line %d", next+1)
		}
		if depth == 0 {
			if strings.TrimSpace(lines[next][closeIndex+1:]) != "" {
				return "", 0, fmt.Errorf("unexpected multiline argument suffix at line %d", next+1)
			}
			return line[:argumentStart] + "()", next - index + 1, nil
		}
	}
	return "", 0, fmt.Errorf("unclosed argument list at line %d", index+1)
}

func argumentDepth(line string, start, initial int) (int, int, error) {
	depth := initial
	closeIndex := -1
	for index := start; index < len(line); index++ {
		switch line[index] {
		case '(':
			depth++
		case ')':
			depth--
			closeIndex = index
			if depth < 0 {
				return depth, closeIndex, errors.New("unbalanced arguments")
			}
		}
	}
	return depth, closeIndex, nil
}

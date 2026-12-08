// Shared diagnostic append validation. Each accepted payload is one compact JSON
// value without a literal newline; platform implementations append exactly one
// terminating newline while holding their descriptor-level serialization lock.
package diagnostic

import (
	"bytes"
	"errors"
)

var ErrUnsupported = errors.New("diagnostic file writes are unsupported")

func completeRecord(payload []byte) ([]byte, error) {
	if len(payload) == 0 || bytes.Contains(payload, []byte{'\n'}) || bytes.Contains(payload, []byte{'\r'}) {
		return nil, errors.New("diagnostic record must be one line")
	}
	record := make([]byte, len(payload)+1)
	copy(record, payload)
	record[len(payload)] = '\n'
	return record, nil
}

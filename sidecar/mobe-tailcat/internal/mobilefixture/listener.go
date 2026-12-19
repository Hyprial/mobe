// Test helpers for a mobile listener owned by the test process.
package mobilefixture

import (
	"crypto/rand"
	"encoding/hex"
	"net"
	"testing"
)

func Listen(t testing.TB) (string, net.Listener) {
	t.Helper()
	var bytes [16]byte
	if _, err := rand.Read(bytes[:]); err != nil {
		t.Fatal(err)
	}
	nonce := hex.EncodeToString(bytes[:])
	listener := listen(t, nonce)
	t.Cleanup(func() { _ = listener.Close() })
	return "local:" + nonce, listener
}

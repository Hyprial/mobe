// Test fixture for scripts/verify/verify_mobile_ipc.py. The child deliberately
// attempts a write after any successful dial, including in the wrong-parent case.
package main

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"os"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/mobileipc"
)

func main() {
	input := bufio.NewScanner(os.Stdin)
	if !input.Scan() {
		os.Exit(2)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	conn, err := mobileipc.Dial(ctx, input.Text())
	if err != nil {
		fmt.Println("rejected")
		return
	}
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(5 * time.Second)); err != nil {
		os.Exit(3)
	}
	if n, err := io.WriteString(conn, "from-go"); err != nil || n != 7 {
		os.Exit(4)
	}
	var reply [11]byte
	if _, err := io.ReadFull(conn, reply[:]); err != nil || string(reply[:]) != "from-python" {
		os.Exit(5)
	}
	fmt.Println("verified")
}

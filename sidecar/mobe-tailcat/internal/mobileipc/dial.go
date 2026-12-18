package mobileipc

import (
	"context"
	"errors"
	"net"
	"os"
	"path"
	"regexp"
	"runtime"
	"strings"
	"time"
)

const dialTimeout = 5 * time.Second

var (
	localTarget = regexp.MustCompile(`^local:[0-9a-f]{32}$`)
	parentPID   = os.Getppid()
	parentAlive = bindParent(parentPID)

	errTarget   = errors.New("invalid mobile IPC target")
	errEndpoint = errors.New("mobile IPC endpoint unavailable or not private")
	errParent   = errors.New("mobile IPC peer is not the live parent process")
)

func ValidSyntax(target string) bool {
	if localTarget.MatchString(target) {
		return true
	}
	if runtime.GOOS != "darwin" && runtime.GOOS != "linux" {
		return false
	}
	address, ok := strings.CutPrefix(target, "unix:")
	return ok && address != "/" && path.IsAbs(address) && path.Clean(address) == address && !strings.ContainsAny(address, "\x00\r\n")
}

func Validate(target string) error {
	if !ValidSyntax(target) {
		return errTarget
	}
	return validateEndpoint(target)
}

func Dial(ctx context.Context, target string) (net.Conn, error) {
	ctx, cancel := context.WithTimeout(ctx, dialTimeout)
	defer cancel()
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	if err := Validate(target); err != nil {
		return nil, err
	}
	if !parentAlive() {
		return nil, errParent
	}
	conn, err := dialEndpoint(ctx, target)
	if err != nil {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return nil, err
	}
	if err := ctx.Err(); err != nil {
		_ = conn.Close()
		return nil, err
	}
	if !parentAlive() {
		_ = conn.Close()
		return nil, errParent
	}
	return conn, nil
}

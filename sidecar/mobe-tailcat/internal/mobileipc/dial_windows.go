package mobileipc

import (
	"context"
	"net"
	"strings"

	winio "github.com/tailscale/go-winio"
	"golang.org/x/sys/windows"
)

func bindParent(pid int) func() bool {
	unavailable := func() bool { return false }
	if pid <= 0 {
		return unavailable
	}
	parent, err := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION|windows.SYNCHRONIZE, false, uint32(pid))
	if err != nil {
		return unavailable
	}
	parentStart, err := processStart(parent)
	selfStart, selfErr := processStart(windows.CurrentProcess())
	if err != nil || selfErr != nil || parentStart > selfStart {
		_ = windows.CloseHandle(parent)
		return unavailable
	}
	return func() bool {
		result, err := windows.WaitForSingleObject(parent, 0)
		return err == nil && result == uint32(windows.WAIT_TIMEOUT)
	}
}

func processStart(process windows.Handle) (int64, error) {
	var created, exited, kernel, user windows.Filetime
	err := windows.GetProcessTimes(process, &created, &exited, &kernel, &user)
	return created.Nanoseconds(), err
}

func validateEndpoint(string) error { return nil }

func dialEndpoint(ctx context.Context, target string) (net.Conn, error) {
	address := `\\.\pipe\mobe-mobile-` + strings.TrimPrefix(target, "local:")
	conn, err := winio.DialPipeContext(ctx, address)
	if err != nil {
		return nil, errEndpoint
	}
	pipe, ok := conn.(interface{ Fd() uintptr })
	var server uint32
	if !ok || windows.GetNamedPipeServerProcessId(windows.Handle(pipe.Fd()), &server) != nil || int(server) != parentPID {
		_ = conn.Close()
		return nil, errParent
	}
	return conn, nil
}

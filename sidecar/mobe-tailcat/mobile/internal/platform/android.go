// Android installs one process-wide getter. The host injects ordinary-UID Java
// NetworkInterface snapshots through JNI; no netlink enumeration, external route
// probe, route mutation or sensitive permission is used. Before injection, or
// when no usable LAN is visible, the getter deliberately degrades to dual-stack
// loopback only. Snapshots are replaced atomically for subsequent getter calls.

//go:build android

package platform

import (
	"sync"

	"tailscale.com/net/netmon"
)

var installOnce sync.Once
var snapshotState struct {
	sync.RWMutex
	interfaces []netmon.Interface
}

func Install() {
	installOnce.Do(func() {
		netmon.RegisterInterfaceGetter(func() ([]netmon.Interface, error) {
			snapshotState.RLock()
			current := snapshotState.interfaces
			snapshotState.RUnlock()
			return interfaceList(current), nil
		})
	})
}

func SetInterfaces(payload string) error {
	parsed, err := parseInterfaces(payload)
	if err != nil {
		return err
	}
	snapshotState.Lock()
	snapshotState.interfaces = parsed
	snapshotState.Unlock()
	return nil
}

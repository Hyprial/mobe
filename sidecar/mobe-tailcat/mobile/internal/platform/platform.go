// Platform-independent parsing and construction of the mobile netmon view.
// Android's ordinary-UID host supplies Java NetworkInterface snapshots through
// a synchronous C ABI copy. Loopback is always first and remains available when
// no external default route exists; all usable IPv4 and IPv6 link addresses are
// additive and never replace it. Interface names carry link-local scope while
// net.IPNet preserves each supplied prefix through netmon. Non-Android targets
// reject snapshot updates.
package platform

import (
	"encoding/json"
	"errors"
	"net"
	"net/netip"

	"tailscale.com/net/netmon"
)

var ErrUnsupported = errors.New("platform interface snapshots are unsupported")

type snapshotInterface struct {
	Name         string            `json:"name"`
	Index        int               `json:"index"`
	MTU          int               `json:"mtu"`
	Up           bool              `json:"up"`
	Broadcast    bool              `json:"broadcast"`
	Loopback     bool              `json:"loopback"`
	PointToPoint bool              `json:"pointToPoint"`
	Multicast    bool              `json:"multicast"`
	Addresses    []snapshotAddress `json:"addrs"`
}

type snapshotAddress struct {
	IP         string `json:"ip"`
	PrefixBits int    `json:"prefixLen"`
}

func loopback() netmon.Interface {
	return netmon.Interface{
		Interface: &net.Interface{Index: 1, MTU: 65536, Name: "lo", Flags: net.FlagUp | net.FlagLoopback},
		AltAddrs: []net.Addr{
			&net.IPNet{IP: net.IPv4(127, 0, 0, 1).To4(), Mask: net.CIDRMask(8, 32)},
			&net.IPNet{IP: net.ParseIP("::1"), Mask: net.CIDRMask(128, 128)},
		},
	}
}

func parseInterfaces(payload string) ([]netmon.Interface, error) {
	var input []snapshotInterface
	if err := json.Unmarshal([]byte(payload), &input); err != nil {
		return nil, err
	}
	result := make([]netmon.Interface, 0, len(input))
	for _, item := range input {
		if item.Name == "" || item.Index <= 0 {
			return nil, errors.New("invalid interface identity")
		}
		mtu := item.MTU
		if mtu <= 0 {
			mtu = 1500
		}
		flags := net.Flags(0)
		if item.Up {
			flags |= net.FlagUp | net.FlagRunning
		}
		if item.Broadcast {
			flags |= net.FlagBroadcast
		}
		if item.Loopback {
			flags |= net.FlagLoopback
		}
		if item.PointToPoint {
			flags |= net.FlagPointToPoint
		}
		if item.Multicast {
			flags |= net.FlagMulticast
		}
		parsed := netmon.Interface{Interface: &net.Interface{Index: item.Index, MTU: mtu, Name: item.Name, Flags: flags}}
		for _, address := range item.Addresses {
			ip, err := netip.ParseAddr(address.IP)
			if err != nil {
				return nil, err
			}
			if ip.IsUnspecified() {
				return nil, errors.New("unspecified interface address")
			}
			if ip.IsLoopback() {
				continue
			}
			ip = ip.Unmap()
			bits := ip.BitLen()
			if address.PrefixBits < 0 || address.PrefixBits > bits {
				return nil, errors.New("invalid interface prefix")
			}
			parsed.AltAddrs = append(parsed.AltAddrs, &net.IPNet{IP: net.IP(ip.AsSlice()), Mask: net.CIDRMask(address.PrefixBits, bits)})
		}
		result = append(result, parsed)
	}
	return result, nil
}

func interfaceList(snapshot []netmon.Interface) []netmon.Interface {
	result := []netmon.Interface{loopback()}
	for _, item := range snapshot {
		if item.Interface == nil || item.Flags&net.FlagUp == 0 || item.Flags&net.FlagLoopback != 0 || len(item.AltAddrs) == 0 {
			continue
		}
		result = append(result, item)
	}
	return result
}

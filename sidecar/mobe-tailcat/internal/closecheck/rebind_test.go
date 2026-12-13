// Decision record: KP-260 waits for parked WireGuard readers before rebinding.
// Each case runs in its own deadline-bounded process so a stuck Close produces
// goroutine stacks without trapping the rest of the suite.
package closecheck

import (
	"context"
	"os"
	"os/exec"
	"runtime"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/tailscale/wireguard-go/tun/tuntest"
	"tailscale.com/envknob"
	"tailscale.com/health"
	"tailscale.com/net/netmon"
	"tailscale.com/tailcfg"
	"tailscale.com/util/eventbus"
	"tailscale.com/util/usermetric"
	"tailscale.com/wgengine/magicsock"
	"tailscale.com/wgengine/wgcfg"
	"tailscale.com/wgengine/wglog"
)

func stacks() string {
	for size := 32 * 1024; ; size *= 2 {
		buf := make([]byte, size)
		if n := runtime.Stack(buf, true); n < size {
			return string(buf[:n])
		}
	}
}

func waitFor(t *testing.T, label string, condition func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !condition() {
		if time.Now().After(deadline) {
			t.Fatalf("did not observe %s\n%s", label, stacks())
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func udpReaders() map[string]struct{} {
	found := make(map[string]struct{})
	for _, stack := range strings.Split(stacks(), "\n\n") {
		if strings.Contains(stack, "sync.(*Cond).Wait(") &&
			strings.Contains(stack, "(*blockForeverConn).ReadFromUDPAddrPort(") &&
			strings.Contains(stack, "(*Device).RoutineReceiveIncoming(") {
			found[strings.Fields(stack)[1]] = struct{}{}
		}
	}
	return found
}

const closeProbeMode = "MOBE_TEST_TAILCAT_CLOSE_MODE"

func runCloseProbe(t *testing.T, testName, mode string, deadline time.Duration) {
	t.Helper()
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), deadline+10*time.Second)
	defer cancel()
	child := exec.CommandContext(ctx, executable, "-test.run=^"+testName+"$", "-test.v", "-test.timeout="+deadline.String())
	child.Env = append(os.Environ(), closeProbeMode+"="+mode)
	out, err := child.CombinedOutput()
	if err != nil {
		t.Fatalf("%s subprocess: %v\n%s", mode, err, out)
	}
	t.Logf("%s subprocess:\n%s", mode, out)
}

func TestWireGuardBindCloseAfterRebind(t *testing.T) {
	mode := os.Getenv(closeProbeMode)
	if mode == "" {
		for _, scenario := range []string{"no-rebind", "forced-derp", "direct-udp"} {
			t.Run(scenario, func(t *testing.T) {
				runCloseProbe(t, "TestWireGuardBindCloseAfterRebind", scenario, 8*time.Second)
			})
		}
		return
	}
	forceDERP := mode != "direct-udp"
	envknob.SetenvForTest(t, "TS_DEBUG_ALWAYS_USE_DERP", strconv.FormatBool(forceDERP))
	bus := eventbus.New()
	defer bus.Close()
	quiet := func(string, ...any) {}
	monitor, err := netmon.New(bus, quiet)
	if err != nil {
		t.Fatal(err)
	}
	defer monitor.Close()
	sock, err := magicsock.NewConn(magicsock.Options{
		EndpointsFunc: func([]tailcfg.Endpoint) {}, Logf: quiet, NetMon: monitor,
		EventBus: bus, HealthTracker: health.NewTracker(bus), Metrics: new(usermetric.Registry),
	})
	if err != nil {
		t.Fatal(err)
	}
	tun := tuntest.NewChannelTUN()
	dev := wgcfg.NewDevice(tun.TUN(), sock.Bind(), wglog.NewLogger(quiet, nil).DeviceLogger)
	if err := dev.Up(); err != nil {
		t.Fatal(err)
	}
	if forceDERP {
		waitFor(t, "both WireGuard UDP readers parked", func() bool { return len(udpReaders()) == 2 })
	} else {
		waitFor(t, "WireGuard receiving on a real UDP socket", func() bool {
			return sock.LocalPort() != 0 && strings.Contains(stacks(), "(*RebindingUDPConn).ReadBatch(")
		})
	}
	if mode != "no-rebind" {
		sock.Rebind()
		t.Log("Rebind returned after UDP readers started")
		if !forceDERP && sock.LocalPort() == 0 {
			t.Fatal("non-forced UDP socket did not survive Rebind")
		}
	}
	if err := sock.Close(); err != nil {
		t.Fatal(err)
	}
	t.Log("magicsock close returned; closing WireGuard device")
	dev.Close()
	if n := strings.Count(stacks(), "(*Device).RoutineReceiveIncoming("); n != 0 {
		t.Fatalf("%d WireGuard receive loops survived Close", n)
	}
	t.Log("WireGuard Close returned; zero surviving receive loops")
}

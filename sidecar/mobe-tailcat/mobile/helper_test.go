// Isolated real Tailcat server and fixed-endpoint DERP relay for the WP5 public
// client tests. The helper is a separate process so client goroutine accounting
// never mistakes server or relay goroutines for a leaked mobile client.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http/httptest"
	"os"
	"strconv"
	"sync/atomic"
	"testing"
	"time"

	"github.com/tailscale/tailcat"
	"tailscale.com/derp/derpserver"
	"tailscale.com/net/stun"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
)

type helperConfig struct {
	Address                 string `json:"address"`
	ClientPrivate           string `json:"clientPrivate"`
	UnadmittedClientPrivate string `json:"unadmittedClientPrivate"`
	ExpectedServerPublic    string `json:"expectedServerPublic"`
}

type helperEvent struct {
	Stage     string `json:"stage"`
	Received  int64  `json:"received,omitempty"`
	Sent      int64  `json:"sent,omitempty"`
	Completed int64  `json:"completed,omitempty"`
	ErrorType string `json:"errorType,omitempty"`
}

type helperRelay struct {
	host     string
	derpPort int
	stunPort int
	derp     *derpserver.Server
	tls      *httptest.Server
	stun     *net.UDPConn
}

func TestWP5HelperProcess(t *testing.T) {
	if os.Getenv("WP5_HELPER") != "1" {
		return
	}
	if err := runWP5Helper(); err != nil {
		fmt.Printf("WP5_HELPER_ERROR type=%T\n", err)
		os.Exit(1)
	}
	os.Exit(0)
}

func runWP5Helper() error {
	derpPort, err := strconv.Atoi(os.Getenv("WP5_DERP_PORT"))
	if err != nil {
		return err
	}
	stunPort, err := strconv.Atoi(os.Getenv("WP5_STUN_PORT"))
	if err != nil {
		return err
	}
	relay := &helperRelay{host: "127.0.0.1", derpPort: derpPort, stunPort: stunPort}
	if err := relay.start(); err != nil {
		return err
	}
	defer relay.close()
	serverPrivate := key.NewNode()
	clientMaster := key.NewNode()
	derived, err := keys.DeriveClientPrivate(clientMaster, serverPrivate.Public())
	if err != nil {
		return err
	}
	server := &tailcat.Server{
		Key: serverPrivate, PresharedKey: tailcat.NewPresharedKey(), Region: relay.region(),
		Logf:        func(string, ...any) {},
		AllowClient: func(candidate key.NodePublic) bool { return candidate == derived.Public() },
	}
	if err := server.Start(); err != nil {
		return err
	}
	defer server.Close()
	listener, err := server.Listen(context.Background(), "tcp", ":18091")
	if err != nil {
		return err
	}
	defer listener.Close()
	var completed atomic.Int64
	go func() {
		for {
			connection, acceptErr := listener.Accept()
			if acceptErr != nil {
				return
			}
			go serveHelperConnection(connection, &completed)
		}
	}()
	clientText, err := clientMaster.MarshalText()
	if err != nil {
		return err
	}
	unadmittedText, err := key.NewNode().MarshalText()
	if err != nil {
		return err
	}
	encoder := json.NewEncoder(os.Stdout)
	if err := encoder.Encode(helperConfig{
		Address: string(server.TailcatAddr()), ClientPrivate: string(clientText),
		UnadmittedClientPrivate: string(unadmittedText), ExpectedServerPublic: serverPrivate.Public().String(),
	}); err != nil {
		return err
	}
	scanner := bufio.NewScanner(os.Stdin)
	for scanner.Scan() {
		switch scanner.Text() {
		case "stop":
			received, sent := relay.metrics()
			relay.close()
			if err := encoder.Encode(helperEvent{Stage: "stopped", Received: received, Sent: sent}); err != nil {
				return err
			}
		case "start":
			if err := relay.start(); err != nil {
				return err
			}
			if err := encoder.Encode(helperEvent{Stage: "started"}); err != nil {
				return err
			}
		case "metrics":
			received, sent := relay.metrics()
			if err := encoder.Encode(helperEvent{Stage: "metrics", Received: received, Sent: sent}); err != nil {
				return err
			}
		case "quit":
			return encoder.Encode(helperEvent{Stage: "quit", Completed: completed.Load()})
		default:
			return errors.New("unknown helper command")
		}
	}
	return scanner.Err()
}

func serveHelperConnection(connection net.Conn, completed *atomic.Int64) {
	defer connection.Close()
	_ = connection.SetDeadline(timeNowPlus(30))
	var request [1]byte
	accepted := false
	for {
		if _, err := io.ReadFull(connection, request[:]); err != nil {
			if !errors.Is(err, io.EOF) {
				return
			}
			if !accepted {
				return
			}
			if _, err := connection.Write([]byte{'r'}); err != nil {
				return
			}
			closeWriter, ok := connection.(interface{ CloseWrite() error })
			if !ok || closeWriter.CloseWrite() != nil {
				return
			}
			completed.Add(1)
			return
		}
		response := byte('s')
		if request[0] == 'w' {
			response = 'a'
		} else if request[0] != 'q' {
			return
		}
		if _, err := connection.Write([]byte{response}); err != nil {
			return
		}
		if request[0] == 'w' {
			accepted = true
		}
	}
}

func timeNowPlus(seconds int) (result time.Time) {
	return time.Now().Add(time.Duration(seconds) * time.Second)
}

func (r *helperRelay) start() error {
	if r.derp != nil {
		return errors.New("relay already running")
	}
	r.derp = derpserver.New(key.NewNode(), func(string, ...any) {})
	r.tls = httptest.NewUnstartedServer(derpserver.Handler(r.derp))
	_ = r.tls.Listener.Close()
	listener, err := net.Listen("tcp4", net.JoinHostPort(r.host, strconv.Itoa(r.derpPort)))
	if err != nil {
		r.derp.Close()
		r.derp = nil
		return err
	}
	r.tls.Listener = listener
	r.tls.StartTLS()
	udpAddress, err := net.ResolveUDPAddr("udp4", net.JoinHostPort(r.host, strconv.Itoa(r.stunPort)))
	if err != nil {
		r.close()
		return err
	}
	r.stun, err = net.ListenUDP("udp4", udpAddress)
	if err != nil {
		r.close()
		return err
	}
	go func(udp *net.UDPConn) {
		buffer := make([]byte, 65536)
		for {
			count, source, readErr := udp.ReadFromUDPAddrPort(buffer)
			if readErr != nil {
				return
			}
			if transaction, parseErr := stun.ParseBindingRequest(buffer[:count]); parseErr == nil {
				_, _ = udp.WriteToUDPAddrPort(stun.Response(transaction, source), source)
			}
		}
	}(r.stun)
	return nil
}

func (r *helperRelay) close() {
	if r.derp != nil {
		r.derp.Close()
	}
	if r.tls != nil {
		r.tls.CloseClientConnections()
		r.tls.Close()
	}
	if r.stun != nil {
		_ = r.stun.Close()
	}
	r.derp = nil
	r.tls = nil
	r.stun = nil
}

func (r *helperRelay) region() *tailcfg.DERPRegion {
	return &tailcfg.DERPRegion{
		RegionID: 901, RegionCode: "wp5-public",
		Nodes: []*tailcfg.DERPNode{{
			Name: "wp5-public-1", RegionID: 901, HostName: r.host,
			IPv4: r.host, IPv6: "none", DERPPort: r.derpPort,
			STUNPort: r.stunPort, STUNTestIP: r.host, InsecureForTests: true,
		}},
	}
}

func (r *helperRelay) metrics() (received, sent int64) {
	if r.derp == nil {
		return 0, 0
	}
	var values map[string]any
	if err := json.Unmarshal([]byte(r.derp.ExpVar(false).String()), &values); err != nil {
		return -1, -1
	}
	receivedValue, _ := values["packets_received"].(float64)
	sentValue, _ := values["packets_sent"].(float64)
	return int64(receivedValue), int64(sentValue)
}

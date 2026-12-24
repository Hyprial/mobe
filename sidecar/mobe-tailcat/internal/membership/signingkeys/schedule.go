// Schedule remembers, for each network and authority device, the last submitted
// key. It counts successful roster refreshes and has no clock or timer; Interval
// is about one hour. Any answer, also a refusal, counts for one interval; without
// an answer the wait doubles up to that interval. Missing asks for one more
// submission only if the authority accepted this same key before, and once per
// refresh. Current names one instance of a network: an answer that arrives after
// that instance was forgotten is dropped, also when the network was rebuilt. A roster
// read before a change of the local key and answered after it can still use up the
// repair: that costs one extra submission, and the next refresh allows it again.
// The caller serializes access.
package signingkeys

const Interval = 60

type Outcome int

const (
	Accepted Outcome = iota
	Refused
	Unreached
)

type attempt struct {
	key      Key
	outcome  Outcome
	failures int
	next     int
	again    bool
}

type Network struct {
	round     int
	repaired  bool
	attempts  map[string]*attempt
	noKeysFor map[string]int
}

type Schedule struct{ networks map[string]*Network }

func (s *Schedule) Current(tailnetID string) *Network {
	if s.networks == nil {
		s.networks = map[string]*Network{}
	}
	n := s.networks[tailnetID]
	if n == nil {
		n = &Network{attempts: map[string]*attempt{}, noKeysFor: map[string]int{}}
		s.networks[tailnetID] = n
	}
	return n
}

func (s *Schedule) IsCurrent(tailnetID string, n *Network) bool {
	return n != nil && s.networks[tailnetID] == n
}

func (s *Schedule) Refreshed(tailnetID string) {
	n := s.Current(tailnetID)
	n.round++
	n.repaired = false
}

func (s *Schedule) Due(tailnetID, authority string, key Key) bool {
	n := s.Current(tailnetID)
	last := n.attempts[authority]
	return last == nil || last.key != key || last.again || n.round >= last.next
}

func (s *Schedule) Done(tailnetID string, n *Network, authority string, key Key, outcome Outcome) {
	if s.networks[tailnetID] != n {
		return
	}
	next := &attempt{key: key, outcome: outcome, next: n.round + Interval}
	if outcome == Unreached {
		wait := 1
		if last := n.attempts[authority]; last != nil && last.key == key && last.outcome == Unreached {
			next.failures = last.failures + 1
			wait = min(1<<min(next.failures, 6), Interval)
		}
		next.next = n.round + wait
	}
	n.attempts[authority] = next
}

func (s *Schedule) Missing(tailnetID string, n *Network, authority string, key Key) bool {
	if s.networks[tailnetID] != n || n.repaired {
		return false
	}
	last := n.attempts[authority]
	if last == nil || last.key != key || last.outcome != Accepted {
		return false
	}
	n.repaired, last.again = true, true
	return true
}

func (s *Schedule) RefusesKeys(tailnetID string, n *Network, authority string) {
	if s.networks[tailnetID] == n {
		n.noKeysFor[authority] = n.round + Interval
	}
}

func (s *Schedule) KeysRefused(tailnetID, authority string) bool {
	n := s.networks[tailnetID]
	return n != nil && n.round < n.noKeysFor[authority]
}

func (s *Schedule) Forget(tailnetID string) { delete(s.networks, tailnetID) }

// Schedule remembers, for each network and authority device, the last submitted
// key. It counts successful roster refreshes and has no clock or timer; Interval
// is about one hour. Any answer, also a refusal, counts for one interval; without
// an answer the wait doubles up to that interval. Missing asks for one more
// submission only if the authority accepted this same key before, and once per
// refresh. A network forgotten during an attempt stays forgotten. The caller
// serializes access.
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

type network struct {
	round     int
	repaired  bool
	attempts  map[string]*attempt
	noKeysFor map[string]int
}

type Schedule struct{ networks map[string]*network }

func (s *Schedule) network(tailnetID string) *network {
	if s.networks == nil {
		s.networks = map[string]*network{}
	}
	n := s.networks[tailnetID]
	if n == nil {
		n = &network{attempts: map[string]*attempt{}, noKeysFor: map[string]int{}}
		s.networks[tailnetID] = n
	}
	return n
}

func (s *Schedule) Refreshed(tailnetID string) {
	n := s.network(tailnetID)
	n.round++
	n.repaired = false
}

func (s *Schedule) Due(tailnetID, authority string, key Key) bool {
	n := s.network(tailnetID)
	last := n.attempts[authority]
	return last == nil || last.key != key || last.again || n.round >= last.next
}

func (s *Schedule) Done(tailnetID, authority string, key Key, outcome Outcome) {
	n := s.networks[tailnetID]
	if n == nil {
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

func (s *Schedule) Missing(tailnetID, authority string, key Key) bool {
	n := s.networks[tailnetID]
	if n == nil || n.repaired {
		return false
	}
	last := n.attempts[authority]
	if last == nil || last.key != key || last.outcome != Accepted {
		return false
	}
	n.repaired, last.again = true, true
	return true
}

func (s *Schedule) RefusesKeys(tailnetID, authority string) {
	n := s.network(tailnetID)
	n.noKeysFor[authority] = n.round + Interval
}

func (s *Schedule) KeysRefused(tailnetID, authority string) bool {
	n := s.networks[tailnetID]
	return n != nil && n.round < n.noKeysFor[authority]
}

func (s *Schedule) Forget(tailnetID string) { delete(s.networks, tailnetID) }

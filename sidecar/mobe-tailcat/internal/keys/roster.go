// Roster boxes use the two device keys pinned in the local membership snapshot.
// The length-prefixed header and public keys are always ordered sender first.
package keys

import (
	"crypto/rand"
	"encoding/base64"
	"errors"
	"regexp"
	"strconv"
	"time"
)

var rosterID = regexp.MustCompile(`^[0-9a-f]{32}$`)
var errRoster = errors.New("invalid roster frame")

type RosterHeader struct {
	V            int    `json:"v"`
	TailnetID    string `json:"tailnetId"`
	SpaceID      string `json:"spaceId"`
	FromDeviceID string `json:"fromDeviceId"`
	ToDeviceID   string `json:"toDeviceId"`
	RequestID    string `json:"requestId"`
	IssuedAtMs   int64  `json:"issuedAtMs"`
	ExpiresAtMs  int64  `json:"expiresAtMs"`
}

func (h RosterHeader) Valid(purpose string, nowMs int64) bool {
	return (purpose == "request" || purpose == "reply") && h.V == 1 &&
		dmID(h.TailnetID) && dmID(h.SpaceID) && dmID(h.FromDeviceID) && dmID(h.ToDeviceID) &&
		h.FromDeviceID != h.ToDeviceID && rosterID.MatchString(h.RequestID) &&
		h.IssuedAtMs > 0 && h.IssuedAtMs < h.ExpiresAtMs && h.ExpiresAtMs <= maxSafeJSONInt &&
		h.ExpiresAtMs-h.IssuedAtMs <= 30000 && h.IssuedAtMs-5000 <= nowMs && nowMs < h.ExpiresAtMs
}

func rosterPayload(purpose, value string, box bool) ([]byte, bool) {
	limit, overhead := 16<<10, 0
	if purpose == "reply" {
		limit = 512 << 10
	} else if purpose != "request" {
		return nil, false
	}
	if box {
		overhead = dmSaltSize + 12 + 16
	}
	data, ok := dmDecode(value, base64.RawURLEncoding.EncodedLen(limit+overhead))
	return data, ok && len(data) > overhead && len(data) <= limit+overhead
}

func ValidRosterPayload(purpose, value string, box bool) bool {
	data, ok := rosterPayload(purpose, value, box)
	clear(data)
	return ok
}

func (m Material) SealRoster(self, peerMaster, peerServer string, h RosterHeader, purpose, plaintext string) (string, error) {
	return m.rosterBox(self, peerMaster, peerServer, h, purpose, plaintext, false)
}

func (m Material) OpenRoster(self, peerMaster, peerServer string, h RosterHeader, purpose, box string) (string, error) {
	return m.rosterBox(self, peerMaster, peerServer, h, purpose, box, true)
}

func (m Material) rosterBox(self, peerMaster, peerServer string, h RosterHeader, purpose, value string, opening bool) (string, error) {
	if !h.Valid(purpose, time.Now().UnixMilli()) || m.ClientPrivate.IsZero() || m.ServerPrivate.IsZero() ||
		(opening && self != h.ToDeviceID) || (!opening && self != h.FromDeviceID) {
		return "", errRoster
	}
	fromMaster, fromServer := m.ClientPublic().String(), m.ServerPublic().String()
	toMaster, toServer := peerMaster, peerServer
	if !validDeviceKeys(fromMaster, fromServer, toMaster, toServer) {
		return "", errRoster
	}
	data, ok := rosterPayload(purpose, value, opening)
	defer clear(data)
	if !ok {
		return "", errRoster
	}
	salt := make([]byte, dmSaltSize)
	if opening {
		fromMaster, fromServer, toMaster, toServer = toMaster, toServer, fromMaster, fromServer
		salt, data = data[:dmSaltSize], data[dmSaltSize:]
	} else if _, err := rand.Read(salt); err != nil {
		return "", errRoster
	}
	aead, err := m.deviceAEAD(peerMaster, peerServer, salt, "mobe-tailcat/org-roster/v1/"+purpose)
	if err != nil {
		return "", errRoster
	}
	aad := dmFields(strconv.Itoa(h.V), purpose, h.TailnetID, h.SpaceID, h.FromDeviceID, h.ToDeviceID,
		h.RequestID, strconv.FormatInt(h.IssuedAtMs, 10), strconv.FormatInt(h.ExpiresAtMs, 10),
		fromMaster, fromServer, toMaster, toServer)
	if opening {
		data, err = aead.Open(nil, nil, data, aad)
		defer clear(data)
	} else {
		data = aead.Seal(salt, nil, data, aad)
	}
	if err != nil || !h.Valid(purpose, time.Now().UnixMilli()) {
		return "", errRoster
	}
	return base64.RawURLEncoding.EncodeToString(data), nil
}

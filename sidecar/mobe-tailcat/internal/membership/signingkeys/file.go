// Package signingkeys keeps the public signing key of each device beside the
// membership store, and decides when a device submits its own key. The file is
// separate because an older sidecar rejects unknown fields in the store itself.
// Contract: contract/sidecar-tailcat/README.md, "设备签名公钥".
//
// Load always returns a usable file: a missing one is empty, a damaged one is
// also empty and reported, because every device submits its key again. Key.Valid
// accepts one spelling only, so that equal keys are equal strings.
//
// Each record names the Member that submitted it. It counts only while the
// current membership row is that same member, so a forgotten or rebuilt network
// and a reused device ID never show another member's key. Other records leave the file with
// its next write. Lookup reports false for a device that is not an active member
// of an open network. Put moves a deviceUid or public key between devices of one
// account and refuses it between accounts. After a failed write the content on
// disk is unknown, so Put writes again even when the key looks unchanged.
package signingkeys

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"strings"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
)

const schemaVersion = 1

var (
	ErrDamaged  = errors.New("signing key file is damaged")
	ErrConflict = errors.New("signing key belongs to another account")
	ErrWrite    = errors.New("signing key file was not written")
)

type Key struct {
	DeviceUID string `json:"deviceUid"`
	PublicKey string `json:"publicKey"`
}

func (k Key) Valid() bool {
	if len(k.DeviceUID) != 32 || strings.Trim(k.DeviceUID, "0123456789abcdef") != "" {
		return false
	}
	raw, err := base64.StdEncoding.Strict().DecodeString(k.PublicKey)
	return err == nil && len(raw) == 32 && base64.StdEncoding.EncodeToString(raw) == k.PublicKey
}

type Member struct {
	Owner        string `json:"owner"`
	MasterPublic string `json:"masterPublic"`
	ServerPublic string `json:"serverPublic"`
}

type Lookup func(tailnetID, deviceID string) (Member, bool)

type record struct {
	Key
	Member
}

type records map[string]map[string]record

type File struct {
	path      string
	write     func(string, []byte) error
	uncertain bool
	tailnets  records
}

type document struct {
	SchemaVersion int     `json:"schemaVersion"`
	Tailnets      records `json:"tailnets"`
}

func Load(path string, decode func([]byte, any) error) (*File, error) {
	f := &File{path: path, write: privatefs.Write, tailnets: records{}}
	if _, err := os.Lstat(path); os.IsNotExist(err) {
		return f, nil
	}
	if privatefs.File(path) != nil {
		return f, ErrDamaged
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return f, ErrDamaged
	}
	var doc document
	if decode(data, &doc) != nil || doc.SchemaVersion != schemaVersion {
		return f, ErrDamaged
	}
	for _, devices := range doc.Tailnets {
		uids, publics := map[string]bool{}, map[string]bool{}
		for _, key := range devices {
			if !key.Valid() || uids[key.DeviceUID] || publics[key.PublicKey] {
				return f, ErrDamaged
			}
			uids[key.DeviceUID], publics[key.PublicKey] = true, true
		}
	}
	f.tailnets = doc.Tailnets
	return f, nil
}

func (f *File) Get(tailnetID, deviceID string, lookup Lookup) (Key, bool) {
	stored, ok := f.tailnets[tailnetID][deviceID]
	member, active := lookup(tailnetID, deviceID)
	if !ok || !active || stored.Member != member {
		return Key{}, false
	}
	return stored.Key, true
}

func (f *File) Put(tailnetID, deviceID string, key Key, lookup Lookup) error {
	self, ok := lookup(tailnetID, deviceID)
	if !ok {
		return ErrConflict
	}
	submitted := record{key, self}
	if !f.uncertain && f.tailnets[tailnetID][deviceID] == submitted {
		return nil
	}
	next := records{tailnetID: {}}
	for tailnet, devices := range f.tailnets {
		for device, stored := range devices {
			member, active := lookup(tailnet, device)
			if !active || stored.Member != member || (tailnet == tailnetID && device == deviceID) {
				continue
			}
			if tailnet == tailnetID && (stored.DeviceUID == key.DeviceUID || stored.PublicKey == key.PublicKey) {
				if member.Owner != self.Owner {
					return ErrConflict
				}
				continue
			}
			if next[tailnet] == nil {
				next[tailnet] = map[string]record{}
			}
			next[tailnet][device] = stored
		}
	}
	next[tailnetID][deviceID] = submitted
	data, err := json.Marshal(document{schemaVersion, next})
	if err != nil || f.write(f.path, data) != nil {
		f.uncertain = true
		return ErrWrite
	}
	f.tailnets, f.uncertain = next, false
	return nil
}

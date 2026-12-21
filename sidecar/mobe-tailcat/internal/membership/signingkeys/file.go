// Package signingkeys keeps the public signing key of each device beside the
// membership store, and decides when a device submits its own key. The file is
// separate because an older sidecar rejects unknown fields in the store itself.
// Contract: contract/sidecar-tailcat/README.md, "设备签名公钥".
//
// Load always returns a usable file: a missing one is empty, a damaged one is
// also empty and reported, because every device submits its key again. Key.Valid
// accepts one spelling only, so that equal keys are equal strings. Put moves a
// deviceUid or public key between active devices of one account and refuses it
// between accounts. Records of inactive devices and forgotten networks leave the
// file with its next write. Owner reports false for a device that is not an
// active member of an open network.
package signingkeys

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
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

type Owner func(tailnetID, deviceID string) (string, bool)

type records map[string]map[string]Key

type File struct {
	path     string
	tailnets records
}

type document struct {
	SchemaVersion int     `json:"schemaVersion"`
	Tailnets      records `json:"tailnets"`
}

func Load(path string) (*File, error) {
	f := &File{path: path, tailnets: records{}}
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
	d := json.NewDecoder(bytes.NewReader(data))
	d.DisallowUnknownFields()
	if d.Decode(&doc) != nil || doc.SchemaVersion != schemaVersion || doc.Tailnets == nil {
		return f, ErrDamaged
	}
	if _, err := d.Token(); err != io.EOF {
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

func (f *File) Get(tailnetID, deviceID string) (Key, bool) {
	key, ok := f.tailnets[tailnetID][deviceID]
	return key, ok
}

func (f *File) Put(tailnetID, deviceID string, key Key, owner Owner) error {
	if current, ok := f.Get(tailnetID, deviceID); ok && current == key {
		return nil
	}
	self, ok := owner(tailnetID, deviceID)
	if !ok {
		return ErrConflict
	}
	next := records{tailnetID: {}}
	for tailnet, devices := range f.tailnets {
		for device, stored := range devices {
			account, active := owner(tailnet, device)
			if !active || (tailnet == tailnetID && device == deviceID) {
				continue
			}
			if tailnet == tailnetID && (stored.DeviceUID == key.DeviceUID || stored.PublicKey == key.PublicKey) {
				if account != self {
					return ErrConflict
				}
				continue
			}
			if next[tailnet] == nil {
				next[tailnet] = map[string]Key{}
			}
			next[tailnet][device] = stored
		}
	}
	next[tailnetID][deviceID] = key
	data, err := json.Marshal(document{schemaVersion, next})
	if err != nil || privatefs.Write(f.path, data) != nil {
		return ErrWrite
	}
	f.tailnets = next
	return nil
}

func (f *File) Forget(tailnetID string) { delete(f.tailnets, tailnetID) }

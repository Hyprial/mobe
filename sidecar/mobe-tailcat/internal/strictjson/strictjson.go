// Package strictjson decodes JSON that has one meaning only. encoding/json takes the
// last of two equal keys, ignores unknown fields and leaves missing ones at zero.
//
// Decode refuses repeated keys at every depth, unknown fields and trailing data.
// Fields refuses missing fields without omitempty and nulls that are not in a
// pointer; with exact it also refuses names in another case. Exact does both.
//
// Frame reads one line of at most limit bytes and returns how much it received, also
// when the line never ends. It may read past the line and drops what follows, so it is
// only for a frame after which the other side waits for a reply. Integers refuses a number that is not an integer from 0 to limit.
package strictjson

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"reflect"
	"strconv"
	"strings"
)

var errShape = errors.New("JSON does not have the expected shape")

func Decode(data []byte, v any) error {
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	if err := unique(d); err != nil {
		return err
	}
	if _, err := d.Token(); err != io.EOF {
		return errShape
	}
	d = json.NewDecoder(bytes.NewReader(data))
	d.DisallowUnknownFields()
	return d.Decode(v)
}

func Exact(data []byte, v any) error {
	if err := Decode(data, v); err != nil {
		return err
	}
	return Fields(data, reflect.TypeOf(v), true)
}

func unique(d *json.Decoder) error {
	token, err := d.Token()
	if err != nil {
		return err
	}
	delim, ok := token.(json.Delim)
	if !ok {
		return nil
	}
	if delim == '{' {
		seen := map[string]bool{}
		for d.More() {
			k, err := d.Token()
			if err != nil {
				return err
			}
			s, ok := k.(string)
			if !ok || seen[s] {
				return errShape
			}
			seen[s] = true
			if err = unique(d); err != nil {
				return err
			}
		}
	} else if delim == '[' {
		for d.More() {
			if err := unique(d); err != nil {
				return err
			}
		}
	} else {
		return errShape
	}
	_, err = d.Token()
	return err
}

func Fields(data []byte, t reflect.Type, exact bool) error {
	if t.Kind() == reflect.Pointer && bytes.Equal(bytes.TrimSpace(data), []byte("null")) {
		return nil
	}
	if t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	if bytes.Equal(bytes.TrimSpace(data), []byte("null")) {
		return errShape
	}
	switch t.Kind() {
	case reflect.Struct:
		var obj map[string]json.RawMessage
		if json.Unmarshal(data, &obj) != nil || obj == nil {
			return errShape
		}
		for i := 0; i < t.NumField(); i++ {
			f := t.Field(i)
			if f.Anonymous && f.Type.Kind() == reflect.Struct && f.Tag.Get("json") == "" {
				if err := Fields(data, f.Type, false); err != nil {
					return err
				}
				continue
			}
			tag := strings.Split(f.Tag.Get("json"), ",")
			raw, ok := obj[tag[0]]
			if !ok {
				if len(tag) > 1 && (tag[1] == "omitempty" || tag[1] == "omitzero") {
					continue
				}
				return errShape
			}
			if err := Fields(raw, f.Type, exact); err != nil {
				return err
			}
			if exact {
				delete(obj, tag[0])
			}
		}
		if exact && len(obj) != 0 {
			return errShape
		}
	case reflect.Slice:
		if t.Elem().Kind() == reflect.Uint8 {
			return nil
		}
		var a []json.RawMessage
		if json.Unmarshal(data, &a) != nil {
			return errShape
		}
		for _, r := range a {
			if err := Fields(r, t.Elem(), exact); err != nil {
				return err
			}
		}
	case reflect.Map:
		var obj map[string]json.RawMessage
		if json.Unmarshal(data, &obj) != nil || obj == nil {
			return errShape
		}
		for _, r := range obj {
			if err := Fields(r, t.Elem(), exact); err != nil {
				return err
			}
		}
	}
	return nil
}

func Frame(reader io.Reader, limit int) ([]byte, int, error) {
	scanner := bufio.NewScanner(reader)
	scanner.Buffer(make([]byte, 4096), limit+1)
	received := 0
	scanner.Split(func(data []byte, atEOF bool) (int, []byte, error) {
		received = len(data)
		if index := bytes.IndexByte(data, '\n'); index >= 0 {
			return index + 1, data[:index], nil
		}
		if atEOF {
			return 0, nil, io.ErrUnexpectedEOF
		}
		return 0, nil, nil
	})
	if scanner.Scan() {
		return scanner.Bytes(), len(scanner.Bytes()), nil
	}
	if err := scanner.Err(); err != nil {
		return nil, received, err
	}
	return nil, received, io.EOF
}

func Integers(data []byte, limit uint64) error {
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	for {
		token, err := d.Token()
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return errShape
		}
		if n, ok := token.(json.Number); ok {
			value, err := strconv.ParseUint(string(n), 10, 64)
			if err != nil || value > limit {
				return errShape
			}
		}
	}
}

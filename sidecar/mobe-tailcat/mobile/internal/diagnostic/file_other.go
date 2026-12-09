// Platforms without the reviewed no-follow and descriptor APIs reject diagnostic
// writes explicitly. There is no fallback to os.OpenFile or path-only checks.

//go:build !android && !darwin && !ios && !linux

package diagnostic

func AppendFile(string, []byte) error { return ErrUnsupported }

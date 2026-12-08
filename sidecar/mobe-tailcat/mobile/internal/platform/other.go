// Non-Android targets retain the pinned engine's native network monitor and do
// not accept Android platform snapshots.

//go:build !android

package platform

func Install() {}

func SetInterfaces(string) error { return ErrUnsupported }

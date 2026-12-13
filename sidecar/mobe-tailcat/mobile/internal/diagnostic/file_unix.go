// Supported Unix diagnostic appends use no-follow, nonblocking open and only the
// resulting descriptor for type, mode and serialization decisions. Under the
// descriptor lock, an existing regular file whose mode differs from 0600 is
// tightened to 0600 and verified before any bytes are written, so diagnostic
// data is never exposed under wider permissions and a failed Fchmod writes
// nothing. The record is written with one write call; if write fails or returns
// short, any written bytes are truncated back to the pre-write length and any
// tightened mode is best-effort restored to the original mode. A process killed
// by a signal after Fchmod or between a short write and rollback can still
// leave tightened permissions or a torn final line. Symlinks, directories and
// FIFOs are rejected before any change. Other platforms have an explicit safe
// fallback.

//go:build android || darwin || ios || linux

package diagnostic

import (
	"errors"
	"io"

	"golang.org/x/sys/unix"
)

func AppendFile(filename string, payload []byte) (result error) {
	record, err := completeRecord(payload)
	if err != nil {
		return err
	}
	flags := unix.O_WRONLY | unix.O_CREAT | unix.O_APPEND | unix.O_NOFOLLOW | unix.O_NONBLOCK | unix.O_CLOEXEC
	fd, err := unix.Open(filename, flags, 0o600)
	if err != nil {
		return err
	}
	defer func() {
		if err := unix.Close(fd); result == nil {
			result = err
		}
	}()
	var stat unix.Stat_t
	if err := unix.Fstat(fd, &stat); err != nil {
		return err
	}
	if stat.Mode&unix.S_IFMT != unix.S_IFREG {
		return errors.New("diagnostic target is not a regular file")
	}
	if err := unix.Flock(fd, unix.LOCK_EX); err != nil {
		return err
	}
	defer func() {
		if err := unix.Flock(fd, unix.LOCK_UN); result == nil {
			result = err
		}
	}()
	if err := unix.Fstat(fd, &stat); err != nil {
		return err
	}
	origPerm := uint32(stat.Mode) & 0o7777
	origSize := stat.Size
	tightened := false
	if origPerm != 0o600 {
		if err := unix.Fchmod(fd, 0o600); err != nil {
			return err
		}
		tightened = true
	}
	if err := unix.Fstat(fd, &stat); err != nil {
		return errors.Join(err, restorePerm(fd, origPerm, tightened))
	}
	if stat.Mode&unix.S_IFMT != unix.S_IFREG || stat.Mode&0o7777 != 0o600 {
		return errors.Join(
			errors.New("diagnostic target permissions are not private"),
			restorePerm(fd, origPerm, tightened),
		)
	}
	count, err := unix.Write(fd, record)
	if err != nil || count != len(record) {
		writeErr := err
		if writeErr == nil {
			writeErr = io.ErrShortWrite
		}
		return errors.Join(writeErr, rollbackAppend(fd, origSize, origPerm, tightened, count > 0))
	}
	return nil
}

func restorePerm(fd int, origPerm uint32, tightened bool) error {
	if !tightened {
		return nil
	}
	return unix.Fchmod(fd, origPerm)
}

func rollbackAppend(fd int, origSize int64, origPerm uint32, tightened bool, wroteBytes bool) error {
	var rollbackErr error
	if wroteBytes {
		if err := unix.Ftruncate(fd, origSize); err != nil {
			rollbackErr = errors.Join(rollbackErr, err)
		}
	}
	if err := restorePerm(fd, origPerm, tightened); err != nil {
		rollbackErr = errors.Join(rollbackErr, err)
	}
	return rollbackErr
}

package foundryhost

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"sync"
	"time"
)

const (
	keepFor     = 30 * 24 * time.Hour
	maxMessages = 60 // of the conversation: older messages are dropped, so that a long conversation stays affordable
)

// store keeps conversations and open pauses as files. The user is part of every file name, so an id that belongs to someone else finds
// nothing. Names are hashed: no user or conversation id is written to disk in clear.
type store struct {
	dir   string
	locks [64]sync.Mutex
}

func newStore(dir string) (*store, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, fmt.Errorf("create the state folder: %w", err)
	}
	s := &store{dir: dir}
	s.prune(time.Now().Add(-keepFor))
	return s, nil
}

func (s *store) prune(before time.Time) {
	entries, err := os.ReadDir(s.dir)
	if err != nil {
		slog.Warn("state folder not read", "error", err)
		return
	}
	for _, entry := range entries {
		if info, err := entry.Info(); err == nil && info.ModTime().Before(before) {
			_ = os.Remove(filepath.Join(s.dir, entry.Name()))
		}
	}
}

func (s *store) name(kind, user, id string) string {
	framed, _ := json.Marshal([]string{kind, user, id}) // framed, so that ("ab", "c") and ("a", "bc") differ
	sum := sha256.Sum256(framed)
	return hex.EncodeToString(sum[:])
}

// lock serialises the requests of one user, so that two requests never overwrite each other's conversation.
func (s *store) lock(user string) (unlock func()) {
	sum := sha256.Sum256([]byte(user))
	mutex := &s.locks[int(sum[0])%len(s.locks)]
	mutex.Lock()
	return mutex.Unlock
}

// load reports false when there is nothing stored under this id for this user.
func (s *store) load(kind, user, id string, value any) (bool, error) {
	data, err := os.ReadFile(filepath.Join(s.dir, s.name(kind, user, id)))
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return true, json.Unmarshal(data, value)
}

// save replaces the file in one step, so a stop in the middle never leaves half a conversation.
func (s *store) save(kind, user, id string, value any) error {
	data, err := json.Marshal(value)
	if err != nil {
		return err
	}
	file, err := os.CreateTemp(s.dir, "new-*") // created with mode 0600
	if err != nil {
		return err
	}
	_, err = file.Write(data)
	if err = errors.Join(err, file.Close()); err == nil {
		err = os.Rename(file.Name(), filepath.Join(s.dir, s.name(kind, user, id)))
	}
	if err != nil {
		_ = os.Remove(file.Name())
	}
	return err
}

func (s *store) remove(kind, user, id string) error {
	return os.Remove(filepath.Join(s.dir, s.name(kind, user, id)))
}
